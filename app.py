import os
import re
import json
import logging
import threading
import time
from datetime import datetime, timezone
from flask import Flask, request, jsonify, render_template_string, Response, make_response, redirect
from flask_cors import CORS
from flask_limiter import Limiter
from werkzeug.middleware.proxy_fix import ProxyFix
from request_ip import client_ip, phone_key, forwarding_snapshot
from models import init_db, get_session, record_unknown_inbound, User, Message, Workout, DailyLog, confirm_workout_today, is_workout_confirmed_today, resolve_pending_clarification, maybe_infer_training_days, set_session_state, clear_session_state, claim_message_sid, release_message_sid
from sms import send_sms, log_incoming, get_twiml_response
from scheduler import start_scheduler
import config
from onboarding_agent import start_onboarding, handle_onboarding_reply
from admin_dashboard import ADMIN_HTML
from admin_system import admin_system_bp
from engagement_tracker import reset_unanswered
from message_buffer import buffer_message

# Arrival clock for the inbound band (tests swap it for a controllable one).
_monotonic = time.monotonic
from memory import build_memory_block, build_memory_block_with_ids, apply_facts, CATEGORIES, update_memory_uses_task, apply_safety_signals_task, extract_and_store_coaching_points_task
from events import apply_event_signals_task
from agent_loop import run_agent_loop
from cost_tracking import track as track_usage
from profile_page import profile_url, verify_profile_token, build_profile_payload
from llm_client import make_client

# ─── Setup ──────────────────────────────────────────
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

app = Flask(__name__)
app.secret_key = config.FLASK_SECRET_KEY
CORS(app, origins=config.ALLOWED_ORIGINS)
# Introspection-driven debug console (/admin/system, /admin/heartbeat,
# /admin/consolidation, /admin/data/<table>, /admin/user/<id>/debug).
app.register_blueprint(admin_system_bp)
# The console's front door (2026-12-16): /admin = Home, /admin/people, /admin/search; the old
# single-page dashboard lives on at /admin/classic (admin() below) until each tab is rebuilt.
from admin_console import admin_console_bp  # noqa: E402
app.register_blueprint(admin_console_bp)
# Retention, Costs, Messages, Meals rebuilt in the shell (2026-12-17); /admin/classic keeps the originals.
from admin_pages import admin_pages_bp  # noqa: E402
app.register_blueprint(admin_pages_bp)
# The team dashboard (2026-12-22): the cued team's own surface (config.TEAM_DASHBOARD_PATH), with its own logins and
# counts only (team_dashboard.py); /admin/team is where the founder hands those logins out.
from team_dashboard import team_bp  # noqa: E402
from team_admin import team_admin_bp  # noqa: E402
app.register_blueprint(team_bp)
app.register_blueprint(team_admin_bp)
from card_page import card_bp
app.register_blueprint(card_bp)
from stat_cards import stat_bp
app.register_blueprint(stat_bp)
from handoffs import handoff_bp  # noqa: E402
app.register_blueprint(handoff_bp)
from computer import computer_bp  # noqa: E402
app.register_blueprint(computer_bp)
# Third-party OAuth connect flow (/c/<provider>, /oauth/<provider>/callback).
# Provider modules register themselves on import; import them here so the registry
# is populated before the first request (each is a no-op behind its own flag).
from integrations.routes import integrations_bp
app.register_blueprint(integrations_bp)
# The invite flow (invites.py): /i/<code> (the link + its preview card), /invite/<code> (the
# inviter's first name for the site's invite screens). Rate-limited below, once the limiter exists.
from invites import invite_bp
app.register_blueprint(invite_bp)
import integrations.providers_boot  # noqa: F401  (registers gcal/strava when wired)


# Failed /admin auth attempts per client IP — request_ip.client_ip (X-Real-IP), NOT
# request.remote_addr: behind Railway that is the edge hop (live 2026-10-16, #241), which
# would pool every visitor's guesses into ~6 shared buckets. Single-dyno memory, same
# caveat as the rate limiter. {ip: deque[monotonic_ts]}.
_ADMIN_FAILS: dict = {}


def _admin_fails(ip: str, now: float) -> "deque":
    from collections import deque
    q = _ADMIN_FAILS.setdefault(ip, deque())
    cutoff = now - config.ADMIN_AUTH_FAIL_WINDOW_S
    while q and q[0] < cutoff:
        q.popleft()
    return q


@app.before_request
def _admin_auth_gate():
    """HTTP Basic auth on everything under /admin (dashboard + debug blueprint +
    the write endpoints). Empty ADMIN_PASSWORD = gate off — non-breaking rollout;
    the system page banners until the var is set.

    Brute-force throttle (2026-10-15): ADMIN_AUTH_MAX_FAILS wrong passwords from one
    IP inside ADMIN_AUTH_FAIL_WINDOW_S → 429 for that IP until the window drains,
    even for the right password. Unauthenticated first hits (no header) don't count:
    that's the browser's normal prompt, not a guess."""
    if not request.path.startswith("/admin"):
        return None
    if not config.ADMIN_PASSWORD:
        return None
    import secrets as _secrets
    import time as _time
    ip = client_ip()
    now = _time.monotonic()
    fails = _admin_fails(ip, now)
    if len(fails) >= config.ADMIN_AUTH_MAX_FAILS:
        logger.warning("ADMIN_AUTH_THROTTLED ip=%s fails=%s", ip, len(fails))
        return Response("Too many attempts. Try again later.", 429, {"Retry-After": str(config.ADMIN_AUTH_FAIL_WINDOW_S)})
    auth = request.authorization
    if auth and auth.type == "basic" and _secrets.compare_digest(
            auth.password or "", config.ADMIN_PASSWORD):
        return None
    if auth is not None:   # a wrong guess, not the browser's first unauthenticated hit
        fails.append(now)
        logger.warning("ADMIN_AUTH_FAILED ip=%s fails=%s/%s", ip, len(fails), config.ADMIN_AUTH_MAX_FAILS)
    return Response("Authentication required", 401,
                    {"WWW-Authenticate": 'Basic realm="cued admin"'})


if not config.ADMIN_PASSWORD:
    logger.warning("ADMIN_PASSWORD not set — /admin console is UNAUTHENTICATED "
                   "(including write actions). Set the env var to enable auth.")

# ProxyFix: Railway runs behind a TCP proxy. x_proto/x_host restore the public
# scheme + host (Twilio signature URL, OAuth redirects); x_for=1 sets remote_addr
# from the rightmost X-Forwarded-For entry. The LIMITER no longer relies on that:
# live 2026-10-16 the buckets were keying on Railway's edge hop (see request_ip.py),
# so its key_func reads X-Real-IP first and logs the raw headers on every 429.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# Rate limiter for the public endpoints (/waitlist, /signup, /signup/channel,
# /activate-sms, /admin via #237). Three layers on the sign-up routes: per client IP
# (request_ip.client_ip), per PHONE (request_ip.phone_key — IP rotation doesn't help
# a script text one victim repeatedly), and one ceiling shared by the text-minting
# routes (config.SIGNUP_GLOBAL_LIMIT — bounds a random-number blast even when IP
# attribution is wrong). Memory backend is single-dyno; switch storage_uri to
# redis:// when Cued scales out.
limiter = Limiter(
    app=app,
    key_func=client_ip,
    storage_uri="memory://",
    default_limits=[],
)
# The invite routes are public and keyed on a guessable code (a first name + four digits):
# per-IP limits keep them from being walked.
limiter.limit("60/minute;600/hour")(invite_bp)
signup_phone_limit = limiter.limit(lambda: config.SIGNUP_PHONE_LIMIT, key_func=phone_key)
signup_global_limit = limiter.shared_limit(lambda: config.SIGNUP_GLOBAL_LIMIT,
                                           scope="signup_texts", key_func=lambda: "all")

@app.errorhandler(429)
def _ratelimit_handler(e):
    """Frontend reads response.json().message — return the spec'd shape. The log
    line carries the resolved key and the raw forwarding headers so a prod 429 is
    attributable (and so the first deploy shows which header Railway fills)."""
    try:
        logger.warning("RATE_LIMITED endpoint=%s limit=%s %s",
                       request.endpoint, getattr(e, "description", ""), forwarding_snapshot())
    except Exception:  # noqa: BLE001 — never let the log line break the 429
        pass
    return jsonify({
        "status": "error",
        "message": "Too many submissions. Try again in a minute.",
    }), 429

# Initialize DB on startup
init_db()


# ─── Decision Extractor ──────────────────────────────
def extract_and_store_decisions(user_id: int, user_message: str, coach_response: str):
    """After each exchange, fill profile fields that are still empty from what they said about themselves
    (profile_from_chat.py: every value needs their own words, and has to be about them in general)."""
    import profile_from_chat as pfc

    session = get_session()
    try:
        user = session.get(User, user_id)
        fields = pfc.missing(user) if user else []
        before = ""
        if fields:
            # What the coach had just asked: "around 1" only means a bedtime next to its question.
            from models import Message
            last_in = (session.query(Message.id).filter(Message.user_id == user_id, Message.direction == "in")
                       .order_by(Message.id.desc()).first())
            if last_in:
                row = (session.query(Message.body)
                       .filter(Message.user_id == user_id, Message.direction == "out", Message.id < last_in[0])
                       .order_by(Message.id.desc()).first())
                before = (row[0] or "")[:1000] if row else ""
    finally:
        session.close()
    if not fields or not (user_message or "").strip():
        return

    try:
        response = make_client().messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=2000,
            messages=[{"role": "user", "content": pfc.prompt(fields, before, user_message, coach_response)}],
        )
        track_usage(user_id, "extract_and_store_decisions",
                    "claude-haiku-4-5-20251001", response)
        # Gate on stop_reason BEFORE parsing: a truncated blob that happens to
        # parse would store fields cut mid-output. Discard; next exchange re-extracts.
        if response.stop_reason == "max_tokens":
            logger.warning("BG_JOB_TRUNCATED site=extract_and_store_decisions user=%s "
                           "max_tokens=%d — discarding, nothing stored", user_id, 2000)
            return
        keep, dropped = pfc.accept(pfc.parse(response.content[0].text), fields, user_message)
        if dropped:
            logger.info("PROFILE_FROM_CHAT_DROPPED user=%s %s", user_id, "; ".join(dropped))
        if not keep:
            return
        session = get_session()
        try:
            user = session.get(User, user_id)
            if not user:
                return
            # Still empty: something else may have written it since.
            still = {pfc.FIELDS[f][0] for f in pfc.missing(user)}
            keep = {c: v for c, v in keep.items() if c in still}
            for column, value in keep.items():
                setattr(user, column, value)
            if keep:
                session.commit()
                logger.info("PROFILE_FROM_CHAT_STORED user=%s %s", user_id, keep)
        finally:
            session.close()
    except Exception as e:
        logger.error(f"Decision extraction failed for user {user_id}: {e}")


# ─── Memory Extractor ────────────────────────────────
def _render_existing_profile_for_prompt(profile: dict) -> str:
    """Render the current user_profile_memory as a per-category list for the
    extraction prompt. Used so Haiku can target `update`/`skip` actions against
    real existing facts via the `replaces_text` byte-exact contract."""
    if not profile:
        return "(no existing facts)"
    lines = []
    for cat in CATEGORIES:
        entries = profile.get(cat) or []
        if not entries:
            continue
        lines.append(f"[{cat}]")
        for e in entries:
            flag = " (safety)" if e.get("safety") else ""
            lines.append(f"  - {e['text']}{flag}")
    return "\n".join(lines) if lines else "(no existing facts)"


def extract_memory_facts(user_id: int, user_message: str, coach_response: str):
    """
    Phase A2/A3 extraction — the MODEL half. Ask the extractor to emit categorized
    fact records with action verbs (add/update/skip) and a safety_critical flag.
    Returns the raw fact list (possibly empty), or None when the output was
    truncated (nothing may be stored from a cut list). Split from the store so
    the live tier-2 replay can judge the model's output on its own.

    Column-as-source-of-truth: the model is told NOT to emit body metrics
    (weight/height/body fat) or dietary identity (diet/restrictions). Those
    fields have typed columns on User and are handled by the A5 regex
    pre-pass + future logic, never by JSON facts.
    """
    import anthropic
    import json

    client = make_client()

    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return None
        existing_profile = dict(user.user_profile_memory or {})
        user_tz = user.user_timezone
    finally:
        session.close()

    from zoneinfo import ZoneInfo
    try:
        _tz = ZoneInfo(user_tz or "America/Los_Angeles")
    except Exception:
        _tz = ZoneInfo("America/Los_Angeles")
    _local = datetime.now(_tz)
    now_line = f"Now: {_local:%A}, {_local:%b} {_local.day}, {_local.year} (user's local time)."

    existing_block = _render_existing_profile_for_prompt(existing_profile)

    prompt = f"""You are maintaining a structured memory of a fitness coaching client from a text-message exchange. You will emit one or more fact records that the storage layer applies verbatim. The storage layer enforces safety; you do not need to.

Categories (use exactly one of these per fact):
  - identity                 — durable identity facts (school, year, job, training partner names, family context)
  - constraints              — injuries, medical issues, doctor's orders, "can't do X" hard limits
  - training_preferences     — exercise/style preferences (loves deadlifts, hates morning cardio, prefers structured plans)
  - communication_preferences— how they want to be coached (blunt callouts, gentle reminders, long explanations, terse replies)
  - schedule                 — recurring time constraints (Tuesdays class-heavy, gym closes 10pm, travels monthly for work)
  - goals                    — durable goals/motivations (lean for summer, train for hike, look good for wedding)
  - food_on_hand             — groceries / food at home not yet eaten ("did a TJ's run, got eggs and ground beef"). Transient inventory: it auto-expires as it's eaten. NEVER put on-hand food in constraints, and it is never safety_critical.
  - food_preferences         — food likes / dislikes / eating habits that are NOT allergies or restrictions (hates canned fish, won't touch protein shakes because of the texture, coffee every morning, skips breakfast). Never in training_preferences.

DO NOT emit facts for these (they have typed columns; storage handles them elsewhere):
  - weight, height, body fat percentage
  - diet identity (vegan, vegetarian, kosher, halal)
  - food allergies / food restrictions (lactose, gluten, "allergic to whey")
  - food context (which dining hall, favorite restaurants)
  - confirmed plan decisions (training split, workout time, coach-set calorie/protein targets)
  - daily step count, how active they are, whether they cook / eat out / use the dining hall (typed columns)
  - fitness apps and wearables they use (Apple Watch, Fitbit, Strava…) and how many days a week they train (typed columns)
  (Macro preferences they track to ON THEIR OWN beyond calories/protein — "I keep fat under 55g and carbs around 250g" — DO belong here, category goals, so the coach can honor them.)

Existing facts (use these for `replaces_text` on `update`, or to decide `skip`):
{existing_block}

User said: "{user_message}"
Coach said: "{coach_response}"

For each new or changed fact, emit a JSON object:
  {{
    "action": "add" | "update" | "skip",
    "category": "<one of the categories above>",
    "text": "<concise statement about the user, present tense>",
    "replaces_text": "<EXACT existing fact text being superseded, byte-for-byte; null if action != update>",
    "safety_critical": <true if this is an injury / medical / doctor's order / hard physical limit; false otherwise>
  }}

Action semantics:
  - add: a genuinely new fact not present in existing facts.
  - update: the user revealed an updated version of an existing durable fact (e.g. gym changed, school year advanced, training partner name changed). `replaces_text` MUST exactly match the existing fact text — if you're not sure of the exact text, use `add` instead.
  - skip: nothing meaningful was revealed, or the candidate is already present even if reworded. Use this liberally — empty output is fine.

{now_line}

Rules:
  - Each fact is one concise sentence written as a statement about the user.
  - NO GENDERED PRONOUNS. Write "their app", "them", "themself" — never his/her/him. The profile already carries gender; a guessed pronoun is wrong half the time and reads back to the user as a stranger's description of them.
  - A FACT IS A COMPLETE STATEMENT, never a clipped phrase. "my gym schedule is all messed up" is NOT the fact "messed up" — it is either "gym schedule is irregular because of a stacked class schedule" or nothing. If you can't write it as a full sentence about the user, skip it.
  - AN ANECDOTE IS NOT A PATTERN. One workout, one meal, one late night, one skipped session says nothing durable ("went to the gym 9-11pm last night" is not a training preference) — unless the user says it's how they usually do things, or the SAME thing has now come up more than once.
  - DIRECT IDENTITY STATEMENTS ALWAYS COUNT: "im cs", "i'm a junior", "i live at the frat", "my roommate lifts too" → identity. Don't skip a plain statement of who they are because it was short.
  - DATES, carefully. Only write a calendar date when the user named a specific day ("friday", "the 24th", "yesterday"). Compute it against Now above — "yesterday" is Now minus ONE day; write BOTH the weekday and the date and make sure they agree (a mismatch means you miscounted; recount). A habit or a recurring situation gets recurring phrasing ("late-evening sessions on stacked days like Thursday"), never a pinned date.
  - Resolve relative dates in fact text to absolute dates against Now above ("tomorrow" → the actual date). Never store bare "today"/"tomorrow"/"this afternoon" — the fact is read on later days, when those words resolve to the wrong day.
  - Do NOT emit temporary states ("is tired today") unless they're a recurring pattern.
  - Do NOT emit anything the coach said unless the user confirmed it.
  - Do NOT emit body metrics or dietary identity (see exclusion list above).
  - Doctor's orders / injuries / medical limits MUST have safety_critical=true.
  - When the user says an injury/illness is OVER, emit the recovered state as its own fact (safety_critical=true, e.g. "shoulder fully recovered") — storage closes the superseded active states it replaces.
  - If nothing meaningful was revealed, return: {{"facts": []}}

Return ONLY valid JSON:
  {{"facts": [<fact object>, ...]}}

Examples:
User: "I tweaked my left shoulder benching today"
→ {{"facts": [{{"action": "add", "category": "constraints", "text": "left shoulder tweaks on heavy bench", "replaces_text": null, "safety_critical": true}}]}}

User: "yeah I switched gyms — using the RSF now instead of my apartment gym"
(existing: "trains at apartment gym")
→ {{"facts": [{{"action": "update", "category": "identity", "text": "trains at the RSF", "replaces_text": "trains at apartment gym", "replaces_text_match_required": true, "safety_critical": false}}]}}

User: "Tuesdays are crushing me with classes"
→ {{"facts": [{{"action": "add", "category": "schedule", "text": "Tuesdays are class-heavy", "replaces_text": null, "safety_critical": false}}]}}

User: "see why my gym schedule is all messed up"
→ {{"facts": []}}   (a complaint, not a fact — and "messed up" alone is a fragment)

User: "lol im cs"
→ {{"facts": [{{"action": "add", "category": "identity", "text": "CS major at UC Berkeley", "replaces_text": null, "safety_critical": false}}]}}

Return ONLY valid JSON."""

    try:
        response = client.messages.create(
            model=config.MEMORY_EXTRACTOR_MODEL,
            # 3000: a dense turn legitimately emits 6-8 facts (~600+ tokens with
            # fences); the old 600 cap sat inside that range. Doubled headroom —
            # truncation here discards the whole fact list.
            max_tokens=3000,
            messages=[{"role": "user", "content": prompt}],
        )
        track_usage(user_id, "extract_and_store_memory",
                    config.MEMORY_EXTRACTOR_MODEL, response)
        # Gate on stop_reason BEFORE parsing: a cut fact list that still parses
        # would write durable memory from an incomplete output. Discard.
        if response.stop_reason == "max_tokens":
            logger.warning("BG_JOB_TRUNCATED site=extract_and_store_memory user=%s "
                           "max_tokens=%d — discarding, nothing stored", user_id, 3000)
            return None
        # ALL text blocks (Sonnet thinks by default → content[0] may be a
        # ThinkingBlock), then the outermost {...} in case of prose around it.
        from agent_loop import _join_text
        raw = _join_text(response.content).replace("```json", "").replace("```", "").strip()
        if "{" in raw and "}" in raw:
            raw = raw[raw.index("{"):raw.rindex("}") + 1]
        data = json.loads(raw)
        return data.get("facts", []) or []
    except Exception as e:
        logger.error(f"Memory extraction failed for user {user_id}: {e}")
        return None


def extract_and_store_memory(user_id: int, user_message: str, coach_response: str):
    """The STORE half: run the extractor, drop what the deterministic sanitizer
    rejects (fragments, weekday/date mismatches), then apply via
    memory.apply_facts() — action verbs, byte-exact replaces_text, the dedup
    ladder, eviction — and write back atomically under a row lock."""
    from memory import sanitize_facts

    facts = extract_memory_facts(user_id, user_message, coach_response)
    if not facts:
        return
    facts, rejected = sanitize_facts(facts, user_id=user_id)
    if rejected:
        logger.info("MEMORY_SANITIZE user=%s rejected=%d kept=%d", user_id, rejected, len(facts))
    if not facts:
        return

    try:
        session = get_session()
        try:
            # Row-lock the user row so concurrent extractions / future uses-bumps
            # serialize on a single critical section. SELECT ... FOR UPDATE is a
            # no-op on SQLite but real on Postgres (production).
            user = session.query(User).filter(User.id == user_id).with_for_update().one_or_none()
            if not user:
                return

            # De-deixis floor (memory-freshness Fix 2): this extractor runs post-turn
            # with no tools, so a time-bound fact it catches can only become memory
            # text — pin any relative day-words to their resolved dates before the
            # text goes durable. (The live "interview this afternoon" entries came
            # from exactly this path.)
            from timefmt import resolve_deixis
            for f in facts:
                if f.get("text"):
                    f["text"] = resolve_deixis(f["text"], user)
            current_profile = dict(user.user_profile_memory or {})
            new_profile, stats = apply_facts(current_profile, facts, user_id=user_id, user=user)
            user.user_profile_memory = new_profile
            # flag_modified is required: SQLAlchemy's JSON tracker treats
            # in-place nested mutations as no-ops. Without this the apply_facts
            # `update` action and the eviction path would silently fail to persist.
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(user, "user_profile_memory")
            session.commit()
            logger.info(
                "MEMORY_EXTRACT user=%s added=%d updated=%d deduped=%d mismatched=%d skipped=%d invalid=%d",
                user.name, stats["added"], stats["updated"], stats["deduped"],
                stats["mismatched"], stats["skipped"], stats["invalid"],
            )
        finally:
            session.close()
    except Exception as e:
        logger.error(f"Memory extraction failed for user {user_id}: {e}")


# ─── Coaching Summarizer (Phase B — watermark-driven incremental) ────────────
#
# Phase B design: eliminate the summary <-> raw-history overlap that the
# original code created by summarizing "all-but-last-8" every 8 turns while
# build_context separately pulled the last 50 raw messages. Messages 9-50
# were double-counted.
#
# New invariant: User.last_compressed_message_id is the watermark. Summary
# owns messages with id <= watermark; raw window owns id > watermark.
# Summarization is incremental — only post-watermark older messages get
# folded into the existing summary, instead of rebuilding wholesale.
#
# Cadence: every 8 messages once we have enough raw history past the
# watermark (>= 16) to keep an 8-message buffer of fresh context unsummarized.

_RAW_BUFFER_BEFORE_COMPRESS = 8  # how many recent messages stay raw, untouched
_MIN_NEW_TO_COMPRESS = 8         # don't run summarizer for <8 new post-watermark messages


# The summary writer on food numbers (2026-12-22): they are foods eaten before, never food on hand. Sent for those
# EATEN_BEFORE_NOT_ON_HAND_ENABLED is on for (trial.py).
EATEN_BEFORE_NOT_ON_HAND = """Food numbers you keep (what a serving of something came to when it was logged) are numbers for foods they have EATEN BEFORE. Head them that way ("numbers from past logs"), with the date last eaten when you know it, and never write them as food they have, keep, carry or can grab. Code shows the coach what is on hand (their pantry) and what was eaten (the log) every turn; a remembered protein bar, last eaten in another country two weeks earlier, was suggested for someone's bag five mornings running. If the existing summary lists such foods as on hand or under a bare heading like "food refs", reword it."""


def maybe_update_coaching_summary(user_id: int):
    """
    Watermark-driven incremental summarization. Folds NEW post-watermark
    messages into the existing summary; advances the watermark. The raw
    window (built in coach.build_context) starts at the watermark, so
    nothing is double-counted.
    """
    import anthropic

    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return

        watermark = user.last_compressed_message_id or 0

        # Count messages above the watermark — that's the "potentially
        # summarizable" pool. We summarize everything except the most
        # recent _RAW_BUFFER_BEFORE_COMPRESS messages, so the active
        # conversation stays raw.
        new_msgs_count = (
            session.query(Message)
            .filter(Message.user_id == user_id, Message.id > watermark)
            .count()
        )

        # Need at least RAW_BUFFER + MIN_NEW above the watermark to even
        # consider running. Otherwise there isn't a useful chunk to compress.
        if new_msgs_count < (_RAW_BUFFER_BEFORE_COMPRESS + _MIN_NEW_TO_COMPRESS):
            return

        # The cohort to summarize: post-watermark, but EXCLUDE the last
        # _RAW_BUFFER_BEFORE_COMPRESS so they stay in the raw window.
        new_to_summarize_count = new_msgs_count - _RAW_BUFFER_BEFORE_COMPRESS

        cohort = (
            session.query(Message)
            .filter(Message.user_id == user_id, Message.id > watermark)
            .order_by(Message.created_at.asc())
            .limit(new_to_summarize_count)
            .all()
        )
        if not cohort:
            return

        new_watermark = cohort[-1].id  # advance to last summarized msg

        # Their LOCAL time, not the server's UTC. Live 2026-12-16 (user 108): her 9:28am briefings were folded in as
        # "~5:30pm weather/water message with gym poll" and an 8:22pm log as "as of 4:23am"; the coach then sat out a
        # whole day waiting for a 5:30pm text that nothing sends.
        from timefmt import to_local as _to_local

        def _stamp(at):
            try:
                return _to_local(at, user).strftime('%b %d %I:%M %p')
            except Exception:  # noqa: BLE001
                return at.strftime('%b %d %I:%M %p') + " UTC"
        conversation_text = "\n".join(
            f"[{_stamp(m.created_at)}] {'Coach' if m.direction == 'out' else user.name}: {m.body}"
            for m in cohort
        )

        existing_summary = user.coaching_summary or "(no prior summary)"
        user_name = user.name
        try:
            import hand_texts as _hand_texts
            _stands = _hand_texts.note_for_summary(session, user_id)
        except Exception:  # noqa: BLE001 — the summary is written without the note
            _stands = ""
    finally:
        session.close()

    client = make_client()

    import trial as _trial
    _eaten_before = (EATEN_BEFORE_NOT_ON_HAND + "\n\n") if _trial.on("EATEN_BEFORE_NOT_ON_HAND_ENABLED", user_id) else ""
    prompt = f"""You are maintaining a rolling summary of an SMS coaching relationship. Your job is to FOLD new conversation into the existing summary — not rebuild it from scratch. Keep useful past context, integrate the new material, drop anything stale.

The user's permanent personal details (preferences, stats, life events) are stored separately in a memory system — do NOT duplicate those here. Focus only on the COACHING ARC: what topics were discussed, what decisions were made, what workouts happened, what adjustments were tried, what the user struggled with or succeeded at.

NEVER record what goes out on a schedule (check-ins, briefings, pings, polls, reminders, recaps, or the time they usually come). Code shows the coach what is actually scheduled; a remembered schedule is a guess, and the coach has waited all day for a text that was never coming. If the existing summary has such a line, drop it.

NEVER record which accounts or integrations are connected (google calendar, bcourses, fitbit / google health, strava, menus). Code tracks connections and shows the coach the live state every turn; a summary line like "Connected feeds: …" goes stale the moment something disconnects and has misled the coach into claiming it could see a calendar it couldn't. If the existing summary has such a line, drop it.

{_eaten_before}{_stands + chr(10) + chr(10) if _stands else ''}Existing summary:
{existing_summary}

NEW conversation to fold in (everything since the last summary update):
{conversation_text}

Return a structured summary under these headers. Keep it tight — each section 1-4 bullets max. Only include sections that have content.

## Coaching Decisions
(e.g., "Set calories at 2200 for cut", "Decided full body 2x/week over PPL")

## Workouts Completed
(e.g., "Apr 15: First full body session — squat, bench, row", "Apr 17: Upper body — bench hit 155x8")

## Adjustments Made
(e.g., "Dropped lateral raises after shoulder discomfort", "Added 15-min walk to rest days")

## Recent Themes
(e.g., "User has been asking about macros breakdown", "Focus recently on form over weight")

## Open Items
(e.g., "User hasn't confirmed training time yet", "Considering whether to add cardio")

Keep under 400 words total. This REPLACES the prior summary — bring forward whatever from it is still load-bearing."""

    try:
        response = client.messages.create(
            model=config.COACH_MODEL,
            # Opus 5.5 (2026-10-26): thinking is always on and bills against max_tokens,
            # so the cap carries the reasoning AND the ≤400-word summary (~700 tokens
            # with headers). Effort low keeps the reasoning short for a fold job.
            max_tokens=4000,
            thinking={"type": "adaptive"},
            output_config={"effort": "low"},
            messages=[{"role": "user", "content": prompt}],
        )
        track_usage(user_id, "maybe_update_coaching_summary",
                    config.COACH_MODEL, response)
        # A partial summary is worse than last cycle's intact one — and advancing
        # the watermark over half-folded messages loses them permanently. Keep
        # both untouched; the next cycle refolds the same cohort (self-healing).
        if response.stop_reason == "max_tokens":
            logger.warning("BG_JOB_TRUNCATED site=maybe_update_coaching_summary user=%s "
                           "max_tokens=%d — keeping prior summary and watermark", user_id, 3000)
            return
        # Read text by block TYPE, never by position: on Opus 5.5 content[0] is a
        # thinking block with no .text — the old content[0].text raised, the write
        # below never ran, the watermark never advanced, and the job re-ran at full
        # cost on EVERY reply (user 77: 27 runs in one afternoon, 2026-10-27).
        from agent_loop import _join_text
        summary = (_join_text(response.content) or "").strip()
        if not summary:
            logger.warning("BG_JOB_EMPTY site=maybe_update_coaching_summary user=%s blocks=%s "
                           "— keeping prior summary and watermark",
                           user_id, [getattr(b, "type", None) for b in response.content])
            return

        session = get_session()
        try:
            user = session.get(User, user_id)
            if user:
                user.coaching_summary = summary
                user.last_compressed_message_id = new_watermark
                session.commit()
                logger.info(
                    "COACHING_SUMMARY_UPDATE user=%s folded=%d new watermark=%d",
                    user_name, len(cohort), new_watermark,
                )
        finally:
            session.close()
    except Exception as e:
        logger.error(f"Summary generation failed for user {user_id}: {e}")


# ─── Buffered Message Processor ─────────────────────
def _react_to_latest_inbound(user_id: int, emoji: str) -> None:
    """Best-effort tapback on the user's newest iMessage (their PR text)."""
    from sms import react_to_latest_inbound
    react_to_latest_inbound(user_id, emoji)


# Phase 6: the single agent loop is the sole responder. When it fails or the lever is
# off, this is the one safe line the user gets — lowercase, in the coach's voice.
SAFE_GLITCH_REPLY = "Sorry, glitched for a sec — say that again?"


_QUESTION_NAME_RE = re.compile(
    r"\?|\b(?:referral|code)\b|"
    r"^\s*(?:where|what|how|why|when|who|which|do|does|is|can|i|what's|whats|where's|hows)\b\s+\S+\s+\S+", re.I)


def _code_reply_done(user_id: int) -> None:
    """A reply answered in code (the program-days yes, the water yes/no, a pantry line, a
    gym-line reply, a terse set) is still an inbound: the typing dots come down AND the
    setup sequence advances, exactly as it does after a model turn (setup_sequence.on_inbound
    at the end of the normal path). Live 2026-10-28 21:38 (user 88): "sounds good" to the
    program brief → "locked in" and a bare return — no calendar offer, no water, no card
    until the sweep cleared the heartbeat's 30-min active-conversation gate. Same hole as
    the closing-ack branch (user 50, 2026-10-11), on every code-answered return."""
    from typing_indicator import typing_stop
    typing_stop(user_id)
    try:
        from setup_sequence import on_inbound as _setup_on_inbound
        _setup_on_inbound(user_id)
    except Exception as e:  # noqa: BLE001 — a setup step must never break the turn
        logger.warning("SETUP_SEQUENCE_CODE_REPLY_FAILED user=%s err=%s", user_id, e)


def _log_turn_latency(user_id: int, timing: dict, t_flush: float, marks: dict) -> None:
    """One line per turn with where the wall time went (founder 2026-11-20: "takes forever
    to reply"). wait = first text's arrival→flush (the band), prelude = flush→model loop
    start (the code-handled paths + their lookups), loop = run_agent_loop (its own
    AGENT_LOOP_TIMING line splits context build / model calls / tools), send = send_sms.
    Never raises."""
    try:
        now = _monotonic()
        wait_s = float((timing or {}).get("wait_s") or 0.0)
        loop_s = marks.get("loop_s", 0.0)
        send_s = marks.get("send_s", 0.0)
        prelude_s = max(0.0, marks.get("loop_start", t_flush) - t_flush)
        total_s = wait_s + (now - t_flush)
        logger.info("TURN_LATENCY user=%s wait_s=%.1f prelude_s=%.1f loop_s=%.1f send_s=%.1f "
                    "total_s=%.1f path=%s messages=%s",
                    user_id, wait_s, prelude_s, loop_s, send_s, total_s,
                    marks.get("path", "model"), (timing or {}).get("messages", "?"))
        lt = marks.get("loop_timing")
        import turn_latency
        turn_latency.record(user_id, path=marks.get("path", "model"), messages=(timing or {}).get("messages"),
                            wait_s=wait_s, prelude_s=prelude_s, loop_s=loop_s, send_s=send_s,
                            total_s=total_s, loop_timing=lt)
        if lt:
            # gate_ms (no-wait replies): time the turn was held at its gate after the first call.
            gate = f" gate_ms={lt.get('gate_ms')}" if lt.get("gate_ms") is not None else ""
            logger.info("AGENT_LOOP_TIMING user=%s context_ms=%s model_ms=%s calls=%d tool_ms=%s%s",
                        user_id, lt.get("context_ms"), lt.get("model_ms"), len(lt.get("model_ms") or []),
                        lt.get("tool_ms"), gate)
    except Exception:  # noqa: BLE001 — telemetry never touches the turn
        pass


def process_buffered_message(user_id: int, combined_body: str, message_type: str, image_url: dict = None,
                             images: list = None, continuation: bool = False, timing: dict = None,
                             buffer_turn=None, documents: list = None, row_ids: list = None):
    """Called by the message buffer after the delay expires. Processes the combined message and sends a response.
    `documents`: the PDF blocks that rode in on this turn (inbound_files.py). Like a photo, a file makes the
    turn the model's — none of the answered-in-code text shortcuts below fire on it.
    `continuation`: this text landed while the previous turn was still being answered (or seconds after) —
    the onboarding path treats it as more of the same thought, not a fresh prompt.
    `timing`: message_buffer's stamps for the TURN_LATENCY line (wait_s, flushed_at).
    `buffer_turn`: no-wait replies (message_buffer.Turn) — this turn started without a wait and may be
    thrown away at the loop's gate if another text lands before it acts (TurnSuperseded, caught at the
    bottom: nothing is sent and the buffer runs the turn again with every text). Every path that runs the
    loop asks the gate — setup or not; a path that answers in code acts at once, as before.
    `row_ids`: the stored ids of the texts in this turn, in order (message_buffer). The reply loop leaves them out of
    the context block it caches, since the turn's own message carries them (agent_loop.run_agent_loop answering=)."""
    _t_flush = _monotonic()
    _body_in = combined_body
    _marks: dict = {}
    from turn_gate import TurnSuperseded as _TurnSuperseded
    session = get_session()
    try:
        user = session.query(User).filter(User.id == user_id).first()
        if not user:
            return
        # No-wait replies: the gate every loop call below is handed. It holds the answer until
        # the floor has passed since the newest text (longer for a plainly unfinished text or
        # a photo with no words), and says no when another text arrived meanwhile.
        _gate_kwargs = {}
        if buffer_turn is not None:
            from inbound_band import act_floor, is_bare_media
            _floor = act_floor(combined_body, bare_photo_last=is_bare_media((buffer_turn.messages or [{}])[-1]))
            _gate_kwargs["commit_gate"] = buffer_turn.gate(_floor)
        from turn_gate import TurnSuperseded
        if user.id in config.REPLY_HOLD_USER_IDS:
            # A turn buffered before the hold went on, or replayed by inbound recovery after a
            # deploy: the hold wins, nothing is sent.
            logger.info("REPLY_HELD_AT_FLUSH user=%s — buffered turn dropped (REPLY_HOLD_USER_IDS)", user.id)
            return
        # The inbound this turn answers — its id goes to the loop's tools (the confirm gate's
        # same-turn check, the card early-send gate, past-report). Never passed before
        # 2026-10-28, so all of those were inert in prod (turn=null on every staged event).
        from models import Message as _Msg
        _last_in = (session.query(_Msg.id).filter(_Msg.user_id == user_id, _Msg.direction == "in")
                    .order_by(_Msg.id.desc()).first())
        inbound_id = _last_in[0] if _last_in else None
        # The texts this turn answers, so the loop can leave them out of the context it caches (they ride in the
        # message it answers). Only when every text of the turn has its stored id; a turn that can be thrown away
        # also builds that context against the arrival of its first text, so its restart reads the same clock.
        _ids = [i for i in (row_ids or []) if i is not None]
        _turn_kwargs = {}
        if _ids and len(_ids) == len(row_ids or []):
            _turn_kwargs["answering"] = _ids
            if buffer_turn is not None:
                try:
                    from datetime import datetime as _dt_first
                    _first = (buffer_turn.messages or [{}])[0].get("received_at")
                    if _first:
                        _turn_kwargs["clock_at"] = _dt_first.fromisoformat(_first)
                except Exception as e:  # noqa: BLE001 — the real clock then
                    logger.warning("TURN_CLOCK_FAILED user=%s err=%s", user_id, e)
        # Release the connection NOW. Everything below is the model turn (seconds to a
        # minute; a hung call, minutes) and it must not run inside an open transaction:
        # on 2026-09-11 a connection left "idle in transaction" through a turn held a
        # users lock that a deploy's ALTER TABLE queued behind — and every users read
        # queued behind the ALTER. `user` stays usable detached (columns are loaded; the
        # turn reads by user.id through its own short sessions).
        session.close()

        # "Read" and the dots already went up on arrival (_process_inbound). Both are
        # re-asserted here: the receipt retries a cold-sidecar miss (live 2026-09-12,
        # first call after idle timed out), and a long buffer can outlive the client's
        # typing indicator. Receipt first so the stamp is never behind the dots.
        from read_receipts import mark_read
        from typing_indicator import typing_keep, typing_release, typing_start, typing_stop
        mark_read(user.id)
        typing_keep(user.id)          # dots now, re-asserted until the reply is about to go (typing_release)

        # iMessage-first signup: their first text IS the channel choice. The hook
        # was deferred at signup; send it now as the reply (it routes blue — the
        # breaker was never tripped) and skip the model. Their "hey cued" is already
        # logged as the inbound; the friend turn starts on their next message.
        from onboarding_agent import awaiting_channel_choice, send_onboarding_hook
        if awaiting_channel_choice(user):
            logger.info("ONBOARDING_HOOK_ON_FIRST_TEXT user=%s", user.id)
            send_onboarding_hook(user.id, reason="first_text")
            typing_stop(user.id)
            return

        # Series §1.4: pantry text ('out of chicken', 'what do i have') is answered
        # in code — one line, no model turn. Flag-gated inside handle_pantry_text.
        if (user.onboarding_step or 0) >= 3 and not (image_url or documents):
            try:
                from receipts import handle_pantry_text, handle_pending_receipt_reply
                pline = (handle_pending_receipt_reply(user.id, combined_body)
                         or handle_pantry_text(user.id, combined_body))
            except Exception as e:  # noqa: BLE001
                logger.error("PANTRY_TEXT_PATH_FAILED user=%s err=%s", user.id, e, exc_info=True)
                pline = None
            if pline:
                send_sms(user.phone, pline, user_id=user.id, message_type="pantry")
                _code_reply_done(user.id)
                return

        # First-card ask: the answer ("bench 35", "no clue") sends the card in code.
        # Live 2026-09-23 (3/3): left to the model, "no clue" got "wanna start today
        # or just planning" and no card. Anything else continues as a normal turn.
        if (user.onboarding_step or 0) >= 3 and not (image_url or documents) and config.START_WORKOUT_TOOL_ENABLED:
            # "I like doing mainly machine exercises… scared of the bar" (live 2026-10-17, user
            # 40, the turn AFTER the first card) → every later card is the machine day, not
            # just the one-off the coach replans now.
            try:
                from workouts.calibrate import maybe_capture_equipment_preference
                maybe_capture_equipment_preference(user.id, combined_body, source="turn")
            except Exception as e:  # noqa: BLE001
                logger.info("EQUIPMENT_PREFERENCE_CAPTURE_FAILED user=%s err=%s", user.id, e)
            try:
                from workouts.calibrate import handle_pending_card_reply
                card_sent = handle_pending_card_reply(user.id, combined_body)
            except Exception as e:  # noqa: BLE001
                logger.error("PENDING_CARD_PATH_FAILED user=%s err=%s", user.id, e, exc_info=True)
                card_sent = False
            if card_sent:
                _code_reply_done(user.id)
                return

        # Program brief: "those days work, or wanna swap any?" — a yes / a list of days / a
        # swap is answered in code (workouts.program.handle_days_reply); anything else is a
        # normal turn (the model has the PROGRAM block and adjust_program).
        if (user.onboarding_step or 0) >= 3 and not (image_url or documents) and getattr(config, "PROGRAM_BRIEF_ENABLED", True):
            try:
                from workouts.program import handle_days_reply
                pline = handle_days_reply(user.id, combined_body)
            except Exception as e:  # noqa: BLE001
                logger.error("PROGRAM_DAYS_PATH_FAILED user=%s err=%s", user.id, e, exc_info=True)
                pline = None
            if pline:
                send_sms(user.phone, pline, user_id=user.id, message_type="program_brief_reply")
                _code_reply_done(user.id)
                return

        # "stop the recaps" / "recaps back on" (nightly_recap.py): answered in code, like the
        # water switch. Short texts only; anything else is a normal turn.
        if (user.onboarding_step or 0) >= 3 and not image_url and getattr(config, "NIGHTLY_RECAP_ENABLED", False):
            try:
                from nightly_recap import handle_text as _recap_switch
                rline = _recap_switch(user.id, combined_body)
            except Exception as e:  # noqa: BLE001
                logger.error("NIGHTLY_RECAP_SWITCH_FAILED user=%s err=%s", user.id, e, exc_info=True)
                rline = None
            if rline:
                send_sms(user.phone, rline, user_id=user.id, message_type="nightly_recap_switch")
                _code_reply_done(user.id)
                return

        # Water-reminder offer: a yes/no to the pending one-line offer is answered in
        # code (water_offer.handle_reply) — creates the interval reminder or remembers
        # the no. Anything else lapses the offer and continues as a normal turn.
        if (user.onboarding_step or 0) >= 3 and not (image_url or documents) and config.WATER_OFFER_ENABLED:
            try:
                from water_offer import handle_reply as _water_offer_reply
                wline = _water_offer_reply(user.id, combined_body)
            except Exception as e:  # noqa: BLE001
                logger.error("WATER_OFFER_PATH_FAILED user=%s err=%s", user.id, e, exc_info=True)
                wline = None
            if wline:
                send_sms(user.phone, wline, user_id=user.id, message_type="water_offer_reply")
                # "yeah sure. I'm pretty sick at the moment…" (live 2026-10-28, user 80): the yes is
                # answered; the rest of the text still runs as this turn's inbound.
                rest = None
                if getattr(config, "WATER_OFFER_REMAINDER_ENABLED", True):
                    try:
                        from water_offer import remainder_after_ack
                        rest = remainder_after_ack(combined_body)
                    except Exception as e:  # noqa: BLE001
                        logger.warning("WATER_OFFER_REMAINDER_FAILED user=%s err=%s", user.id, e)
                if rest:
                    logger.info("WATER_OFFER_REMAINDER user=%s rest=%r", user.id, rest[:80])
                    combined_body = rest
                else:
                    _code_reply_done(user.id)
                    return

        # Series §2.7: opt-in replies / 'handle the line for me' / 'not going' — in code.
        if (user.onboarding_step or 0) >= 3 and not (image_url or documents):
            try:
                from gym_beats import handle_text as _gym_text
                gline = _gym_text(user.id, combined_body)
            except Exception as e:  # noqa: BLE001
                logger.error("GYM_TEXT_PATH_FAILED user=%s err=%s", user.id, e, exc_info=True)
                gline = None
            if gline:
                send_sms(user.phone, gline, user_id=user.id, message_type="gym_reply")
                if gline.startswith("Got it — I'll handle it from now on"):
                    from gym_beats import propose as _gym_propose
                    s2 = get_session()
                    try:
                        u2 = s2.get(User, user.id)
                        beat = _gym_propose(u2, s2)
                    finally:
                        s2.close()
                    if beat and beat.kind in ("line_d2", "line_d1"):
                        send_sms(user.phone, beat.text, user_id=user.id, message_type=beat.message_type)
                _code_reply_done(user.id)
                return

        # Series §2.8: 'heading to the gym' while the line's on → the join link (or the
        # queue, if opted in) in code, before any model turn. Meter-gated, not beats-gated.
        if (user.onboarding_step or 0) >= 3 and not (image_url or documents):
            try:
                from gym_beats import heading_out as _heading_out
                hbeat = _heading_out(user.id, combined_body)
            except Exception as e:  # noqa: BLE001
                logger.error("GYM_HEADING_OUT_PATH_FAILED user=%s err=%s", user.id, e, exc_info=True)
                hbeat = None
            if hbeat:
                send_sms(user.phone, hbeat.text, user_id=user.id, message_type=hbeat.message_type)
                logger.info("GYM_HEADING_OUT user=%s kind=%s", user.id, hbeat.kind)
                _code_reply_done(user.id)
                return

        # Workout card, Phase 4: with a session open, a terse set ('190 x4',
        # 'only got 3', 'skipped incline') or a close ('done') is handled in code —
        # exactly one line back ('swapped it in.' / the PR line), never a model turn.
        if (user.onboarding_step or 0) >= 3:
            try:
                from workouts.session_ops import apply_text_update
                line = apply_text_update(user.id, combined_body)
            except Exception as e:  # noqa: BLE001 — never let the card path break a turn
                logger.error("WORKOUT_TEXT_PATH_FAILED user=%s err=%s", user.id, e, exc_info=True)
                line = None
            if line is not None:
                if line:
                    send_sms(user.phone, line, user_id=user.id, message_type="workout_set")
                    if "PR" in line:
                        _react_to_latest_inbound(user.id, "emphasize")   # ‼️ = the hype tapback
                _code_reply_done(user.id)
                return

        # Intake in the loop (intake.py, founder 2026-11-21): a mid-setup turn is the agent
        # loop's turn with the SETUP block — the meal, the reminder, the link, the search AND
        # the next setup question in one reply. Flag + allowlist; the loop failing falls
        # through to the detours and the intake agent below, as before.
        if (user.onboarding_step or 0) < 3 and config.SINGLE_AGENT_LOOP_ENABLED:
            import intake
            if intake.enabled_for(user):
                _marks["loop_start"] = _monotonic()
                _marks["path"] = "intake_loop"
                handled = intake.handle_turn(user, combined_body, message_type, image_url=image_url, images=images,
                                             continuation=continuation, inbound_id=inbound_id, **_gate_kwargs)
                if handled:
                    _marks["loop_s"] = _monotonic() - _marks["loop_start"]
                    _log_turn_latency(user.id, timing, _t_flush, _marks)
                    return
                logger.warning("INTAKE_LOOP_FELL_THROUGH user=%s — the intake agent answers this turn", user.id)

        # Re-engaged mid-setup user (onboarding_reengage.py, food-first window): their reply
        # to "what have u eaten today?" goes to the agent loop — log_meal + the numbers — not
        # back into the questionnaire. Once a meal is logged, code asks the next intake field
        # with the reason attached, and the intake agent takes over again.
        if (user.onboarding_step or 0) < 3:
            try:
                from onboarding_reengage import food_first_active, meal_logged_since, intake_hook_line, last_nudge_at
                food_first = food_first_active(session, user)
            except Exception as e:  # noqa: BLE001
                logger.warning("REENGAGE_FOOD_FIRST_CHECK_FAILED user=%s err=%s", user.id, e)
                food_first = False
            if food_first and config.SINGLE_AGENT_LOOP_ENABLED:
                since = last_nudge_at(session, user.id)
                try:
                    response_text = run_agent_loop(user, combined_body, message_type, image_data=image_url,
                                                   image_data_list=images, continuation=continuation,
                                                   documents=documents,
                                                   message_id=inbound_id, **_gate_kwargs,
                                                   **(_turn_kwargs if combined_body == _body_in else {}))
                except TurnSuperseded:
                    raise
                except Exception as e:  # noqa: BLE001
                    logger.error("REENGAGE_FOOD_FIRST_LOOP_FAILED user=%s err=%s", user.id, e, exc_info=True)
                    response_text = None
                if response_text is not None:
                    from agent_tools import pop_turn_state, REACTION_ONLY_SENTINEL
                    if (response_text or "").strip().lower() == REACTION_ONLY_SENTINEL:
                        response_text = ""
                    turn = pop_turn_state(user.id)
                    if response_text:
                        from agent_loop import _LOOP_DEGRADE_REPLY
                        send_sms(user.phone, response_text, user_id=user.id, message_type=message_type,
                                 reply_to_sid=turn.get("reply_to"), as_written=response_text != _LOOP_DEGRADE_REPLY)
                    logged = bool(since) and meal_logged_since(session, user.id, since)
                    if logged and not (response_text or "").rstrip().endswith("?"):
                        send_sms(user.phone, intake_hook_line(user), user_id=user.id, message_type="onboarding")
                    if not response_text:
                        typing_stop(user.id)
                    logger.info("REENGAGE_FOOD_FIRST_TURN user=%s meal_logged=%s", user.id, logged)
                    threading.Thread(target=extract_and_store_memory, args=(user.id, combined_body, response_text),
                                     daemon=True).start()
                    return
                # the loop failed → the intake agent answers, as before

        # A meal (or any photo) from a user still in setup (onboarding_meals.py, founder
        # 2026-10-27): the normal loop logs it and says the numbers, stats in the same text
        # land on the profile, then code asks the next intake field. Flow continues.
        if (user.onboarding_step or 0) < 3 and config.SINGLE_AGENT_LOOP_ENABLED:
            import onboarding_meals
            try:
                meal_turn = onboarding_meals.is_meal_turn(combined_body, has_image=bool(image_url or images),
                                                          user_id=user.id)
            except Exception as e:  # noqa: BLE001
                logger.warning("ONBOARDING_MEAL_CHECK_FAILED user=%s err=%s", user.id, e)
                meal_turn = False
            if meal_turn:
                onboarding_meals.begin_turn(user.id)
                try:
                    response_text = run_agent_loop(user, combined_body, message_type, image_data=image_url,
                                                   image_data_list=images, continuation=continuation,
                                                   documents=documents,
                                                   message_id=inbound_id, **_gate_kwargs,
                                                   **(_turn_kwargs if combined_body == _body_in else {}))
                except TurnSuperseded:
                    raise
                except Exception as e:  # noqa: BLE001
                    logger.error("ONBOARDING_MEAL_LOOP_FAILED user=%s err=%s", user.id, e, exc_info=True)
                    response_text = None
                finally:
                    onboarding_meals.end_turn(user.id)
                if response_text is not None:
                    from agent_tools import pop_turn_state, REACTION_ONLY_SENTINEL
                    if (response_text or "").strip().lower() == REACTION_ONLY_SENTINEL:
                        response_text = ""
                    turn = pop_turn_state(user.id)
                    if response_text:
                        from agent_loop import _LOOP_DEGRADE_REPLY
                        send_sms(user.phone, response_text, user_id=user.id, message_type=message_type,
                                 reply_to_sid=turn.get("reply_to"), as_written=response_text != _LOOP_DEGRADE_REPLY)
                    onboarding_meals.absorb_stats(user.id, combined_body)
                    session.expire_all()
                    fresh = session.get(User, user.id)
                    nxt = None
                    if not (response_text or "").rstrip().endswith("?"):
                        nxt = onboarding_meals.continue_line(fresh)
                        if nxt:
                            send_sms(user.phone, nxt, user_id=user.id, message_type="onboarding")
                    if not response_text and not nxt:
                        typing_stop(user.id)
                    logger.info("ONBOARDING_MEAL_TURN user=%s reply=%r next_ask=%s", user.id,
                                (response_text or "")[:60], bool(nxt))
                    threading.Thread(target=extract_and_store_memory, args=(user.id, combined_body, response_text),
                                     daemon=True).start()
                    return
                # the loop failed → the intake agent answers, as before

        # If user is still in onboarding, route to onboarding handler
        if (user.onboarding_step or 0) < 3:
            from onboarding_agent import coach_turn_text, latest_message_id
            _marks["loop_start"] = _monotonic()
            _marks["path"] = "onboarding"
            before_id = latest_message_id(user.id)
            handle_onboarding_reply(user, combined_body, continuation=continuation)
            _marks["loop_s"] = _monotonic() - _marks["loop_start"]
            _log_turn_latency(user.id, timing, _t_flush, _marks)
            # Onboarding turns are FULL of durable life facts (their classes, where
            # they eat, gear, year) and until 2026-09-11 none of it reached memory —
            # this branch returned before the post-reply extraction below. Run the
            # same memory extraction normal turns get (background, best-effort). The
            # coach's turn can be several bubbles (reaction + summary) — hand it all.
            reply_text = coach_turn_text(user.id, before_id)
            threading.Thread(
                target=extract_and_store_memory,
                args=(user.id, combined_body, reply_text),
                daemon=True,
            ).start()
            return

        # Phase 6: the single agent loop is the SOLE responder — the legacy
        # classifier->specialists fallback is gone (deleted with the pipeline). On any
        # runtime failure (or the loop turned off via the SINGLE_AGENT_LOOP_ENABLED
        # lever, or an empty result), send ONE safe minimal line in the coach's voice
        # and log loudly at ERROR so the turn is easy to debug. No legacy call.
        response_text = None
        loop_raised = False
        _marks["loop_start"] = _monotonic()
        if config.SINGLE_AGENT_LOOP_ENABLED:
            # A text that lands after this turn has acted is folded into its reply (config.LATE_TEXT_FOLD_*).
            _late_kwargs = {}
            if (buffer_turn is not None and config.LATE_TEXT_FOLD_ENABLED
                    and (not config.LATE_TEXT_FOLD_USER_IDS or user.id in config.LATE_TEXT_FOLD_USER_IDS)):
                import message_buffer as _mb
                _late_kwargs["late_texts"] = lambda: _mb.take_late_texts(buffer_turn)
            try:
                response_text = run_agent_loop(user, combined_body, message_type, image_data=image_url,
                                               image_data_list=images, continuation=continuation,
                                               documents=documents,
                                               message_id=inbound_id, **_gate_kwargs, **_late_kwargs,
                                               **(_turn_kwargs if combined_body == _body_in else {}))
            except TurnSuperseded:
                raise
            except Exception as e:
                loop_raised = True
                logger.error("AGENT_LOOP_FAILED user=%s text=%r err=%s",
                             user.id, (combined_body or "")[:200], e, exc_info=True)
                response_text = None
        if response_text is None:
            # The exception path above already logged with a full traceback; a disabled
            # loop or a None result still needs one loud ERROR marker before the safe reply.
            if not loop_raised:
                logger.error("AGENT_LOOP_NO_RESPONSE user=%s enabled=%s text=%r",
                             user.id, config.SINGLE_AGENT_LOOP_ENABLED, (combined_body or "")[:200])
            response_text = SAFE_GLITCH_REPLY

        # Send the response — threaded on the message the coach chose, if any. A
        # reaction-only turn returns "" : the tapback was the reply, send nothing
        # and clear the typing bubble (no text is coming). Belt to the loop's
        # suspenders: the literal sentinel must never reach a phone.
        from agent_tools import pop_turn_state, REACTION_ONLY_SENTINEL
        if (response_text or "").strip().lower() == REACTION_ONLY_SENTINEL:
            logger.info("SENTINEL_SWALLOWED_AT_SEND user=%s", user.id)
            response_text = ""
        turn = pop_turn_state(user.id)
        if turn.get("folded_texts"):
            # Texts folded into this turn after it started: everything after the reply (memory, lessons,
            # decisions) reads them with the first one, since they were answered together.
            combined_body = "\n".join([combined_body or ""] + list(turn["folded_texts"])).strip()
        if turn.get("sunday_no") and not loop_raised:
            # The answer to a Sunday "not this week" (sunday_review.py): one small line, no question,
            # and the week card behind it whether or not the coach remembered to queue it.
            try:
                from sunday_review import no_line
                response_text = no_line(user, combined_body)
                if "progress" not in (turn.get("stat_cards") or []):
                    turn.setdefault("stat_cards", []).append("progress")
            except Exception as e:  # noqa: BLE001
                logger.warning("SUNDAY_NO_SHAPE_FAILED user=%s err=%s", user.id, e)
        _marks["loop_s"] = _monotonic() - _marks["loop_start"]
        _marks["loop_timing"] = turn.get("timing")
        _t_send = _monotonic()
        # A card the coach asked to land first (send_stat_card first=true: the day's picture, then the list
        # under it) goes before its text. Never on a glitch reply (the turn that queued it didn't finish).
        if turn.get("stat_cards_first") and response_text and not loop_raised:
            from agent_tools import flush_stat_cards
            flush_stat_cards(user.id, turn, before_reply=True)
        typing_release(user.id)       # the reply is going out now: no more re-asserts behind it
        if response_text:
            # An effect was asked for the coach's own words: never for a glitch reply that isn't them (own_texts.py).
            from agent_loop import _LOOP_DEGRADE_REPLY
            _fx = {"effect": turn["effect"]} if (turn.get("effect") and not loop_raised
                                                 and response_text != _LOOP_DEGRADE_REPLY) else {}
            # The coach's own words go as written; the code-written stand-ins (a glitch, the loop's "Got it.") are
            # the code's, and go out in their language when they have one set (language.py).
            send_sms(user.phone, response_text, user_id=user.id, message_type=message_type,
                     reply_to_sid=turn.get("reply_to"),
                     as_written=response_text not in (SAFE_GLITCH_REPLY, _LOOP_DEGRADE_REPLY, "Got it"), **_fx)
        else:
            logger.info("REACTION_ONLY_TURN user=%s — no text sent", user.id)
            typing_stop(user.id)
            _marks["path"] = "reaction_only"     # no reply text: kept apart from reply time
        _marks["send_s"] = _monotonic() - _t_send
        _log_turn_latency(user.id, timing, _t_flush, _marks)
        try:
            import turn_context as _turn_context           # what the coach did, beside what it saw
            _turn_context.finish(turn.get("turn_context_id"), turn.get("trace"), response_text,
                                 model=turn.get("model") or config.AGENT_LOOP_MODEL,
                                 effort=getattr(config, "AGENT_LOOP_EFFORT", None))
        except Exception as e:  # noqa: BLE001
            logger.warning("TURN_CONTEXT_FINISH_HOOK_FAILED user=%s err=%s", user.id, e)
        # Stat cards the coach queued (send_stat_card) land AFTER its line unless it asked for them first,
        # never on a glitch reply. With no text at all, every queued card goes here.
        if turn.get("stat_cards") and not loop_raised:
            from agent_tools import flush_stat_cards
            if not response_text:
                turn.pop("stat_cards_first", None)
            flush_stat_cards(user.id, turn)
        # What a tool queued to follow the reply as its own bubble (send_invite_link: the line,
        # then the link card). Sent even after a glitch reply: they asked for it and the tool ran.
        if turn.get("after_reply"):
            from agent_tools import flush_after_reply
            flush_after_reply(user.id, turn)
        # What the photos on this turn showed, saved on their message so later turns can read it (photo_notes.py).
        if turn.get("photo_blocks"):
            import photo_notes
            photo_notes.flush(user.id, turn)
        # The workout card's setup step the coach asked for (setup_close.send_card_setup): after its line.
        if turn.get("card_setup_after_reply") and not loop_raised:
            import setup_close
            setup_close.flush_card_setup(user.id, turn)
        # The setup poll the coach chose to send now (setup_sequence.send_setup_menu): after its reply.
        if turn.get("setup_menu_after_reply") and not loop_raised:
            import setup_sequence as _setup_sequence
            _setup_sequence.flush_menu(user.id, turn)

        # Setup sequence (setup_sequence.py): while they're engaged in the hours after
        # onboarding, the next owed setup step (a connect offer, then the first card)
        # follows the coach's reply — one step per text, only once the previous step was
        # answered. Best-effort; never blocks the turn.
        if not loop_raised:
            try:
                from setup_sequence import on_inbound as _setup_on_inbound
                _setup_on_inbound(user.id)
            except Exception as e:  # noqa: BLE001
                logger.warning("SETUP_SEQUENCE_INBOUND_FAILED user=%s err=%s", user.id, e)

        # Detect end-of-workout signals and clear session state
        end_signals = ["done", "finished", "that's it", "thats it", "heading out", "heading home", "leaving gym", "left the gym"]
        if any(sig in combined_body.lower() for sig in end_signals):
            clear_session_state(user.id)

        # Extract and store any confirmed decisions (runs in background, doesn't block)
        threading.Thread(
            target=extract_and_store_decisions,
            args=(user.id, combined_body, response_text),
            daemon=True,
        ).start()

        # A5 safety pre-pass: now runs SYNCHRONOUSLY at the top of the webhook
        # (see Fix 5 comment there). The previous daemon spawn here was
        # bypassed by every webhook early-return path (goodnight, ack-
        # suppression, logging-mode intercept), which silently dropped
        # injuries reported alongside any of those signals. Removed.

        # Extract and store user memory (runs in background, doesn't block)
        threading.Thread(
            target=extract_and_store_memory,
            args=(user.id, combined_body, response_text),
            daemon=True,
        ).start()

        # A6: tag substantive coaching points delivered this turn so the
        # coach can reference them rather than re-deliver them next time.
        threading.Thread(
            target=extract_and_store_coaching_points_task,
            args=(user.id, combined_body, response_text),
            daemon=True,
        ).start()

        # Coaching lessons (lessons.py): did they just CORRECT the coach? Flag + cue
        # gated inside the task (no model call on an ordinary turn).
        from lessons import extract_and_store_lesson_task
        threading.Thread(
            target=extract_and_store_lesson_task,
            args=(user.id, combined_body, response_text),
            daemon=True,
        ).start()

        # A4: async uses-bump for memory entries that were rendered into the
        # agent's context this turn. We collect ids for every agent map and
        # dedupe — bump_uses is keyed by id, so duplicates are free. Pure-Python
        # (no DB) so this is cheap to compute synchronously before queueing the
        # actual DB write to the daemon thread.
        try:
            injected_ids = set()
            for _atype in ("nutrition", "training", "readiness", "coach"):
                _, _ids = build_memory_block_with_ids(user, _atype)
                injected_ids.update(_ids)
            # Lessons render every turn via build_loop_context; count that as a use
            # so eviction order (lowest-uses-first) doesn't target them first.
            try:
                from lessons import lessons_block
                _, _lids = lessons_block(user)
                injected_ids.update(_lids)
            except Exception:  # noqa: BLE001
                pass
            if injected_ids:
                threading.Thread(
                    target=update_memory_uses_task,
                    args=(user.id, list(injected_ids)),
                    daemon=True,
                ).start()
        except Exception as _e:
            logger.warning(f"memory uses-bump queueing failed for user {user.id}: {_e}")

        # Update coaching summary periodically (runs in background, doesn't block)
        threading.Thread(
            target=maybe_update_coaching_summary,
            args=(user.id,),
            daemon=True,
        ).start()

    except _TurnSuperseded:
        # No-wait replies: a newer text arrived before this turn acted. Nothing was written
        # or sent; the buffer runs the turn again with every text. The dots stay up — a
        # reply is still coming.
        try:
            from agent_tools import pop_turn_state as _drop_turn_state
            _drop_turn_state(user_id)
        except Exception:  # noqa: BLE001
            pass
        logger.info("TURN_SUPERSEDED user=%s after_s=%.1f messages=%s — a newer text arrived before "
                    "this turn acted; re-running with it", user_id,
                    float((timing or {}).get("wait_s") or 0.0) + (_monotonic() - _t_flush),
                    (timing or {}).get("messages", "?"))
    except Exception as e:
        logger.error(f"Error processing buffered message for user {user_id}: {e}", exc_info=True)
        try:
            from typing_indicator import typing_stop as _typing_stop
            _typing_stop(user_id)  # no reply is coming — don't leave the bubble up
        except Exception:  # noqa: BLE001
            pass
        try:
            s2 = get_session()  # the outer session is already closed by design
            try:
                u = s2.query(User).filter(User.id == user_id).first()
                phone = u.phone if u else None
            finally:
                s2.close()
            if phone:
                send_sms(phone, "Something went wrong on my end — I'll be back shortly.", user_id=user_id)
        except Exception:
            pass
    finally:
        try:
            from typing_indicator import typing_release as _typing_release
            _typing_release(user_id)       # every way out of the turn stops the dots being re-asserted
        except Exception:  # noqa: BLE001
            pass
        session.close()  # no-op when already closed


# ─── Goodnight Detection ─────────────────────────────
def _is_training_day_confirmation(body: str) -> bool:
    """
    Detect when a user is confirming they're training today.
    Intentionally tight — false negatives (missing a confirmation and
    skipping the pre-workout nudge) are much better than false positives
    (flagging a rest day and nagging someone who's not training).

    Rules:
    - Explicit negation anywhere → always False
    - Must match a specific multi-word phrase or clear gym/lift keyword
    - Ambiguous replies ("maybe", "depends", "probably") → False
    """
    body_lower = body.lower().strip()

    # Negation check — bail immediately if any negative marker present
    negations = ["nah", "nope", "no ", "not ", "rest day", "rest today",
                 "skipping", "skip", "off day", "taking the day", "taking a day",
                 "maybe", "depends", "probably not", "might not", "idk", "not sure"]
    if any(neg in body_lower for neg in negations):
        return False

    # Positive signals — must be specific enough to rule out casual use
    training_signals = [
        "going to gym", "going to the gym", "heading to gym", "heading to the gym",
        "training today", "working out today", "gym today", "yeah gym", "yep gym",
        "lifting today", "hitting the gym", "hitting legs", "hitting chest",
        "hitting back", "hitting arms", "hitting shoulders",
        "legs today", "chest today", "back today", "arms today", "shoulders today",
        "push today", "pull today", "upper today", "lower today",
        "got a workout", "doing a workout", "getting a workout in",
        "yeah training", "yep training", "yeah working out", "yep working out",
    ]
    return any(signal in body_lower for signal in training_signals)


# Fix 1: closing-acknowledgment suppression. Token-based detection so the
# whole message must be ack-only ("ok" / "alr bet") — never just "ack-leading"
# (which would falsely suppress "ok can you help"). Suppression only fires
# post-onboarding, when the coach's last outbound has no open question, and
# when there's been a recent outbound at all (avoids suppressing first
# contact after a long quiet window).
_ACK_TOKENS = frozenset({
    "ok", "okay", "k", "kk", "alr", "aight", "ight", "bet", "word",
    "cool", "coolcool", "got", "gotit", "gotchu", "gotcha", "fasho",
    "facts", "yup", "yep", "yessir", "sg", "alright", "ty", "thanks",
    "damn", "💪", "👍", "🙏",
})
_ACK_PHRASES = frozenset({
    "got it", "sounds good", "will do", "ok cool", "ok bet",
    "thank you", "appreciate it", "ok thanks", "alr thanks",
    # "ig" / "i guess" are deliberately NOT here (founder, 2026-09-13: "ig is not
    # always a conversation ender"). They go to the model, which voice.md tells not
    # to re-deliver its last message — the fix for the live "Ig" pep-talk repeat
    # lives at the prompt layer, not in this list.
})


def is_closing_acknowledgment(body: str) -> bool:
    """True when the body is *exclusively* ack tokens. Token-based, not
    prefix-based — 'ok can you help' must NOT suppress."""
    # "Ok?" / "cool?" is a prompt for more, not a closing ack (live 2026-10-05, user 48:
    # "Ok?" got a 👍 and nothing else while he was asking what to do next).
    if body.strip().endswith("?"):
        return False
    b = body.lower().strip().rstrip(".!?").strip()
    if not b:
        return False
    if b in _ACK_PHRASES:
        return True
    tokens = b.split()
    if not tokens:
        return False
    return all(t.rstrip(".!?,") in _ACK_TOKENS for t in tokens)


def should_suppress_ack(user_id: int, body: str) -> bool:
    """Full Fix 1 condition. Returns True if the inbound is a pure ack AND
    there's no open question to answer.

    Suppression conditions (ALL must hold):
      1. is_closing_acknowledgment(body)
      2. No question (?) in coach's most recent outbound sent in last 30 min
      3. There WAS at least one outbound in the last 12 hours (avoid
         suppressing first contact after a long quiet window)
    """
    if not is_closing_acknowledgment(body):
        return False

    from datetime import datetime, timezone as _tz, timedelta
    s = get_session()
    try:
        last_out = (
            s.query(Message)
            .filter(Message.user_id == user_id, Message.direction == "out")
            .order_by(Message.created_at.desc())
            .first()
        )
        if not last_out or not last_out.created_at:
            # No prior outbound at all — let the message through (cold start).
            return False
        last_out_ts = last_out.created_at
        if last_out_ts.tzinfo is None:
            last_out_ts = last_out_ts.replace(tzinfo=_tz.utc)
        now = datetime.now(_tz.utc)
        age = now - last_out_ts
        # No outbound in last 12h → treat ack as a conversation opener.
        if age > timedelta(hours=12):
            return False
        # Last outbound within 30 minutes AND contains a '?' anywhere
        # → ack is answering an open question; let it through.
        if age <= timedelta(minutes=30) and "?" in (last_out.body or ""):
            return False
        return True
    finally:
        s.close()


# ─── Waitlist endpoint helpers ─────────────────────────────────────────────
def _normalize_phone(raw: str, strict: bool = False) -> str:
    """Normalize a US phone to E.164 (+1XXXXXXXXXX).

    strict=True (used by /waitlist): rejects anything that isn't 10 digits
    (after stripping non-digits), 11 digits starting with 1, or already
    properly formatted +1XXXXXXXXXX / +XX...

    strict=False (legacy behavior of /signup and /activate-sms): permissively
    auto-prepends +1 to whatever digits are left. Has a known bug where it
    will mangle international numbers if the user accidentally deletes the +,
    but fixing it touches the chat overlay flow and is out of scope for the
    waitlist work.
    """
    if not raw:
        raise ValueError("Phone number is required.")
    raw = raw.strip()
    if raw.startswith("+"):
        digits = re.sub(r"\D", "", raw)
        if 11 <= len(digits) <= 15:
            return "+" + digits
        if strict:
            raise ValueError("Please enter a valid phone number.")
        return raw
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    if strict:
        raise ValueError("Please enter a 10-digit US phone number.")
    return "+1" + digits


def _waitlist_channel_state(u) -> tuple:
    """(label, badge class) for the admin waitlist tab — a code-owned reading of the
    channel columns: opted in > chose SMS > link sent (provisioned, not yet texted)
    > never provisioned. Tells the admin whether Activate will go blue."""
    if u.imessage_opted_in_at:
        return ("iMessage ✓", "badge-green")
    if u.photon_user_id and (u.preferred_channel or "sms") == "sms":
        return ("SMS", "badge-gray")
    if u.photon_user_id:
        return ("link sent", "badge-blue")
    return ("—", "badge-gray")


_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

def _looks_like_email(s: str) -> bool:
    """Cheap email format check. Not RFC-perfect; just rejects obvious junk."""
    return bool(s) and len(s) <= 200 and bool(_EMAIL_RE.match(s.strip()))


# Explicit sign-offs: count at any hour. Implicit ones ("night", "gn", "bye",
# "ttyl", "peace out"): only in the evening window — "night" alone at 3pm is
# never a goodnight. Live 2026-09-12 15:43 PDT: "That was last nights dinner"
# matched the substring "night" and the coach sent "Get some rest. Hit me up in
# the morning." to someone who had just woken up (and set quiet_until to the
# next wake time — a mute). Word boundaries + exclusions + the hour gate fix it.
_GOODNIGHT_EXPLICIT = (
    "goodnight", "good night", "going to sleep", "going to bed", "gonna sleep",
    "gonna go to bed", "gts", "ima sleep", "ima gts", "ima go to bed",
    "heading to bed", "off to bed", "crashing now", "night night", "nighty night",
)
_GOODNIGHT_IMPLICIT = ("night", "gn", "ttyt", "talk tomorrow", "ttyl", "bye", "byw", "peace out")
_GOODNIGHT_NOT = ("last night", "tonight", "nights", "night's", "night before", "other night",
                  "all night", "every night", "night shift", "night class", "late night", "night out")
# Uncertainty / inability to sleep is venting, NOT a signoff. Live 2026-09-26: "idek if
# ima sleep tn tho" matched "ima sleep" and fired the wind-down (set quiet_until, sent a
# goodnight). Someone unsure they'll sleep — or who can't — is the opposite of turning in.
_GOODNIGHT_NEGATE = ("idk if", "idek if", "dunno if", "not sure if", "no idea if", "unsure if",
                     "if ima sleep", "if im gonna sleep", "if imma sleep", "if i'll sleep",
                     "if ill sleep", "if i sleep", "if i even sleep", "whether i",
                     "cant sleep", "can't sleep", "cannot sleep", "cant fall asleep",
                     "can't fall asleep", "cant even sleep", "can't even sleep",
                     "might not sleep", "may not sleep", "prob wont sleep", "probably wont sleep",
                     "wont sleep", "won't sleep", "not gonna sleep", "not going to sleep",
                     "no sleep", "unable to sleep", "hard to sleep", "trouble sleeping",
                     "cant seem to sleep", "can't seem to sleep")
_GOODNIGHT_EVENING = (20, 5)  # implicit forms count only from 8pm to 5am local


def is_goodnight_signal(body: str, *, local_hour: int = None) -> bool:
    """Detect if the user is signaling end-of-conversation. Whole-word matches
    only, never inside "last night" / "tonight" / "nights". Implicit forms need
    the evening window when `local_hour` is given (the webhook passes it)."""
    import re as _re
    body_lower = (body or "").lower().strip().rstrip(".!")
    if len(body_lower) >= 40:
        return False
    if any(ex in body_lower for ex in _GOODNIGHT_NOT):
        return False
    # Uncertainty / inability to sleep is venting, not a signoff — never wind down on it.
    if any(neg in body_lower for neg in _GOODNIGHT_NEGATE):
        return False
    def _has(phrase):
        return _re.search(r"(?<![a-z])" + _re.escape(phrase) + r"(?![a-z])", body_lower) is not None
    if any(_has(p) for p in _GOODNIGHT_EXPLICIT):
        return True
    if any(_has(p) for p in _GOODNIGHT_IMPLICIT):
        if local_hour is None:
            return True
        start, end = _GOODNIGHT_EVENING
        return local_hour >= start or local_hour < end
    return False


# ─── Twilio Webhook (incoming SMS) ──────────────────
def _process_inbound(session, user, from_number, body, message_sid, image_url, image_data,
                     channel="sms", provider_sid=None, image_list=None, has_voice=False,
                     instant=False, arrived_at=None, reply_to_sid=None, documents=None, file_markers=None):
    """The inbound pipeline, from the idempotency claim through the buffer arm.

    Extracted verbatim from the Twilio webhook (Photon migration Phase 4B) so
    the iMessage door (/internal/inbound) dispatches into the SAME code — one
    pipeline, two transports. `user` is already resolved (each route handles the
    unknown-sender case its own way); `from_number` is the buffer key (the
    user's E.164 phone on both channels); `message_sid` is the idempotency key
    (Twilio MessageSid or Photon message id); `image_url` is the has-image
    signal, `image_data` the base64 block the model sees. Returns the TwiML
    tuple the webhook needs; the iMessage route ignores it.

    `documents` are the PDF blocks the model reads on this turn and `file_markers` the
    "[file attached: …]" markers for every file that came, opened or not (inbound_files.py).
    The markers ride on the STORED row and the buffered turn only — `body` stays the
    person's own words for every code check below (a filename like "bench press
    program.pdf" must never read as a workout log or a goodnight)."""
    documents = list(documents or [])
    turn_body = " ".join([body, *(file_markers or [])]).strip() if file_markers else None
    # Webhook idempotency (claim-at-top): a Twilio retry of the SAME MessageSid
    # — which a slow synchronous classify_message can trigger by blowing the
    # ~15s webhook timeout — is deduped here before any state write, so we don't
    # double-log the message / double-write meals. Fail-open: a missing sid or
    # an unexpected claim error falls through and processes. The claim is
    # RELEASED in the except handler so a crash-after-claim can be retried.
    if not claim_message_sid(message_sid, user.id):
        logger.info("WEBHOOK_DUPLICATE sid=%s user=%s", message_sid, user.name)
        return get_twiml_response(), 200, {"Content-Type": "text/xml"}

    # Inbound kinds step 5a: a voice memo came with (or instead of) the words. The marker
    # rides in `body` from here — the stored row keeps it (the window records that audio
    # came) and the buffered turn carries it to the agent loop, which swaps it for the
    # honesty note. The bytes themselves stop at the route until transcription (5b).
    if has_voice:
        from sms import VOICE_MARKER
        body = f"{body} {VOICE_MARKER}".strip()

    # They texted: if the coach had gone silent on them (gone_quiet.py), it is back, before this turn runs.
    try:
        import gone_quiet
        gone_quiet.lift(user, session)
    except Exception as e:  # noqa: BLE001
        logger.warning("GONE_QUIET_LIFT_FAILED user=%s err=%s", user.id, e)
    # Same for repeating pings that were stopped because they went quiet (quiet_pings.py).
    try:
        import quiet_pings
        quiet_pings.lift(user, session)
    except Exception as e:  # noqa: BLE001
        logger.warning("QUIET_PINGS_LIFT_FAILED user=%s err=%s", user.id, e)

    # Photon migration: breaker reset. An iMessage arriving FROM this user is
    # proof the pipe works for them — clear channel_failed_over so the next
    # outbound goes blue again. No timers, no polling; the user's own message
    # is the health check. A Twilio inbound proves nothing about iMessage and
    # never clears it.
    if channel == "imessage" and user.channel_failed_over:
        user.channel_failed_over = False
        user.channel_failover_at = None
        session.commit()
        logger.info("IMESSAGE_BREAKER_RESET user_id=%s — inbound iMessage proves the pipe", user.id)
    # The ask itself: a blue text from a provisioned user still on SMS (the "no iPhone" tap
    # at sign-up — Theo u62 10-15, Maddy u100 11-20 — or move_to_imessage's invite just
    # tapped) IS the proof their line works for them. Flip here, not in the tool: flipping
    # before they've texted the line routes the next reply into Photon's consent gate.
    if (channel == "imessage" and getattr(config, "IMESSAGE_INBOUND_FLIPS_CHANNEL_ENABLED", True)
            and (user.preferred_channel or "sms") != "imessage" and user.photon_user_id):
        user.preferred_channel = "imessage"
        # When they moved, for the card step they have not had yet (setup_sequence.late_card_due).
        from sqlalchemy.orm.attributes import flag_modified as _fm
        from datetime import datetime as _dt_mv, timezone as _tz_mv
        _feats = dict(user.features_introduced) if isinstance(user.features_introduced, dict) else {}
        _feats["moved_to_imessage_at"] = _dt_mv.now(_tz_mv.utc).replace(tzinfo=None, microsecond=0).isoformat()
        user.features_introduced = _feats
        _fm(user, "features_introduced")
        session.commit()
        logger.info("IMESSAGE_CHANNEL_FLIPPED_ON_INBOUND user_id=%s — they texted their line", user.id)

    # Their first inbound iMessage is the proof the shared-pool consent gate is open
    # for this number. Stamped once, in code; the admin waitlist tab reads it and a
    # waitlister's activation relies on it (blue first try, no link).
    if channel == "imessage" and not user.imessage_opted_in_at:
        from datetime import datetime as _dt_in, timezone as _tz_in  # `datetime` is rebound below
        user.imessage_opted_in_at = _dt_in.now(_tz_in.utc).replace(tzinfo=None)
        session.commit()
        logger.info("IMESSAGE_OPTED_IN user_id=%s", user.id)

    # Clear quiet_until if it's passed or if user is texting us
    # quiet_until is stored as naive UTC
    if user.quiet_until:
        from datetime import datetime as _dt, timezone as _tz_clear
        if _dt.now(_tz_clear.utc).replace(tzinfo=None) >= user.quiet_until or body.strip():
            user.quiet_until = None
            session.commit()

    # Log the incoming message immediately. has_image mirrors classify_message's
    # presence signal: the stored row must record that media arrived (the base64
    # never persists), or the window can't distinguish "no image ever came" from
    # "image came, detail not saved" — the tenders-confabulation gap.
    _row_id = log_incoming(user.id, turn_body if turn_body is not None else body, has_image=image_url is not None,
                           channel=channel, provider_sid=provider_sid, reply_to_sid=reply_to_sid)

    # "Read" the moment it lands (founder 2026-09-22: "read receipt as soon as they
    # send their message, then the typing animation"). Every branch below — ack 👍,
    # goodnight, logging mode, the buffer — is a reply to a message we have read, so
    # the stamp goes up here, once, after the row exists (mark_read resolves the
    # Photon id from the latest inbound row). Fire-and-forget; SMS resolves to nothing.
    if channel == "imessage":
        try:
            from read_receipts import mark_read
            mark_read(user.id)
        except Exception:  # noqa: BLE001 — a receipt never touches the pipeline
            pass

    # Waitlist gate (2026-09-19): a pending user who texts the line — the "hey cued"
    # opt-in tap from the site's success screen, or a curious SMS — is held HERE, in
    # code. One holding line, then silence until the admin activates them: no safety
    # pass, no buffer, no model, and never the hook (awaiting_channel_choice and
    # send_fallback_hooks refuse pending users too). Their inbound is logged above and
    # the opt-in stamp is already written, so activation goes blue first try.
    if user.waitlist_status == "pending":
        from models import Message as _Msg
        from onboarding_agent import waitlist_hold_text
        held_before = (session.query(_Msg.id)
                       .filter(_Msg.user_id == user.id, _Msg.direction == "out",
                               _Msg.message_type == "waitlist_hold").first() is not None)
        if not held_before:
            send_sms(user.phone, waitlist_hold_text(user.name), user_id=user.id, message_type="waitlist_hold")
        logger.info("WAITLIST_INBOUND_HELD user=%s channel=%s replied=%s", user.id, channel, not held_before)
        return get_twiml_response(), 200, {"Content-Type": "text/xml"}

    # STOP opt-out flow (deterministic, flag-gated). "STOP"/"UNSUBSCRIBE" as the whole
    # message (any case, period optional) → a confirmation; a second STOP opts out; "pause" pauses; ANY inbound
    # resumes an opted-out user. Terminal (no further processing) when it sent a
    # confirmation, opted them out, or paused; otherwise falls through to the coach.
    from optout import handle_optout_flow
    if handle_optout_flow(session, user, body, message_id=message_sid, channel=channel):
        return get_twiml_response(), 200, {"Content-Type": "text/xml"}

    # Reply hold (config.REPLY_HOLD_USER_IDS): the founder is answering this person by hand.
    # Their text is already logged and marked read above and STOP was honoured just above; from
    # here nothing answers it — no code-handled reply, no buffer, no model turn, no setup step.
    # The safety pre-pass still runs (regex only, no send) and the silence counter still resets.
    if user.id in config.REPLY_HOLD_USER_IDS:
        apply_safety_signals_task(user.id, body)
        reset_unanswered(user.id)
        logger.info("REPLY_HELD user=%s channel=%s — logged, not answered (REPLY_HOLD_USER_IDS)", user.id, channel)
        return get_twiml_response(), 200, {"Content-Type": "text/xml"}

    # bCourses feed link (Part 1.4, flag-gated): a pasted Canvas calendar-feed URL is
    # a code-handled connect — store it, reply "got it", first sync in the background.
    # Terminal: the coach never gets a bearer-ish URL as a question to answer.
    if config.BCOURSES_ENABLED:
        from integrations.bcourses import handle_inbound_feed_url
        if handle_inbound_feed_url(session, user, body, channel=channel):
            return get_twiml_response(), 200, {"Content-Type": "text/xml"}

    # Canvas access token (Part 1.4b, flag-gated): a pasted personal access token is
    # validated against Canvas, stored encrypted, scrubbed from the logged inbound,
    # and answered in code. Terminal either way (valid or not) — a bearer token is
    # never handed to the model as a message to reply to.
    if config.CANVAS_ENABLED:
        from integrations.canvas import handle_inbound_token
        if handle_inbound_token(session, user, body, channel=channel):
            return get_twiml_response(), 200, {"Content-Type": "text/xml"}

    # Fix 5: safety pre-pass runs SYNCHRONOUSLY at the top of the webhook,
    # BEFORE any branch (goodnight, ack-suppression, logging mode, classify,
    # buffer). Closes a pre-existing prod hole where goodnight messages
    # bypassed safety extraction entirely (the daemon spawn in
    # process_buffered_message never fired because goodnight returns
    # before buffer_message). Safe to inline because the task is regex-
    # only (no LLM), idempotent, and dedup-safe per its own docstring.
    # Runs per raw message, before buffer combination — more robust
    # than running on the combined blob.
    apply_safety_signals_task(user.id, body)

    # Fix 3 event floor: synchronous, deterministic detection of the two
    # nudge-critical statuses (went_to_gym, in_class) — same floor pattern as
    # the safety pre-pass, and for the same reason: the failure being fixed is
    # "I *just* said it", so the scheduler gates must be able to read it
    # immediately, without waiting on the buffer or an LLM. Regex only.
    apply_event_signals_task(user.id, body)

    # Reset engagement decay counter on any reply
    reset_unanswered(user.id)

    # Resolve pending clarification
    resolve_pending_clarification(user.id, body)

    # Fix 1: closing-acknowledgment suppression. Post-onboarding, when
    # the user replies with a pure ack ("ok", "alr bet") AND the coach's
    # most recent outbound has no open '?', end the turn silently —
    # log_incoming + reset_unanswered already ran upstream; the safety
    # pre-pass (Fix 5) already ran above. We just need to cancel the
    # buffer and return empty TwiML. This breaks the wind-down loop
    # and skips a Sonnet call.
    # Daily rhythm: "drank" / "done" / 👍 right after a water ping is the same closure
    # (reminders.is_water_ack) and rides this SAME branch — no second handler.
    from reminders import is_water_ack
    if (user.onboarding_step or 0) >= 3 and (should_suppress_ack(user.id, body) or is_water_ack(user.id, body)):
        from message_buffer import cancel_buffer
        cancel_buffer(from_number)
        # Rule 1 of reactions, deterministically: a standalone "ok" never reaches the
        # model (this branch drops it before the buffer — live 2026-09-11 the founder's
        # bare "Ok" got nothing), and the only honest reply to a closing ack IS a 👍.
        # No model call; the sidecar resolves message_sid (the Photon id). Never a
        # strike (reaction rows are excluded from every silence gate). SMS: silent, as before.
        reacted = False  # "Read" already went up when the inbound was logged
        if config.IMESSAGE_REACTIONS_ENABLED and channel == "imessage" and message_sid:
            try:
                from sms import react_to_message
                reacted = react_to_message(user.id, message_sid, "like")
            except Exception as e:  # noqa: BLE001 — a tapback must never break the webhook
                logger.warning("ACK_REACTION_FAILED user=%s err=%s", user.id, e)
        logger.info(f"Fix 1: suppressed closing ack '{body!r}' for {user.name}"
                    + (" — 👍 tapback sent" if reacted else ""))
        # A closing ack is still an inbound: right after the summary it is exactly the
        # "engaged" moment the setup sequence advances on (live 2026-10-11 19:22, user 50:
        # "Ok" → 👍 and no calendar offer — this branch returns before the buffer, so
        # setup_sequence.on_inbound never ran and the offer waited for the sweep).
        try:
            from setup_sequence import on_inbound as _setup_on_inbound
            _setup_on_inbound(user.id)
        except Exception as e:  # noqa: BLE001 — a setup step must never break the webhook
            logger.warning("SETUP_SEQUENCE_ACK_FAILED user=%s err=%s", user.id, e)
        return get_twiml_response(), 200, {"Content-Type": "text/xml"}

    # Classify the message
    message_type = classify_message(body, has_image=image_url is not None)

    # Onboarding users get NO training-state writes from the keyword classifier. Live
    # 2026-09-22 (user 42): a pasted six-day PPL routine matched the lift keywords at
    # 3:46am — workout_confirmed on the day + at_gym — while onboarding was still
    # collecting the profile.
    _pb_onboarded = (user.onboarding_step or 0) >= 3

    # Their own words name the RSF → it goes on file as their gym (the only writer of
    # users.which_gym; the RSF hours fit and hours context key off it).
    try:
        from gym_on_file import note_gym_from_text
        note_gym_from_text(user.id, body)
    except Exception as e:  # noqa: BLE001
        logger.warning("GYM_ON_FILE_FAILED user=%s err=%s", user.id, e)

    # Track workout intent. The one-shot Workout row was the LEGACY writer; the loop's
    # log_workout tool is the single writer now (read-before-write, split day, sets).
    # The state writes (confirmed today / at_gym) stay — cheap, idempotent, and read by
    # gym_beats + the heartbeat + the session auto-expire.
    if message_type == "workout_log" and _pb_onboarded:
        confirm_workout_today(user.id)
        if config.AT_GYM_SKIPS_PAST_REPORT_ENABLED and is_past_workout_report(body):
            logger.info("AT_GYM_SKIPPED_PAST_REPORT user=%s body=%r", user.id, (body or "")[:80])
        else:
            set_session_state(user.id, "at_gym", said=(body or "")[:200])
        threading.Thread(target=maybe_infer_training_days, args=(user.id,), daemon=True).start()

    if message_type == "workout_request" and _pb_onboarded:
        confirm_workout_today(user.id)
        set_session_state(user.id, "at_gym")
        threading.Thread(target=maybe_infer_training_days, args=(user.id,), daemon=True).start()

    # Catch training-day confirmations that don't look like workout logs —
    # e.g. "yeah hitting legs today" in reply to the morning briefing.
    # Only fires if today's workout hasn't been confirmed yet.
    if message_type == "freeform" and _pb_onboarded and not is_workout_confirmed_today(user.id):
        if _is_training_day_confirmation(body):
            confirm_workout_today(user.id)
            # `said` lets workouts.said_sessions write the row later if no card ever opens
            # (live 2026-10-30, user 51: "hitting the gym now, just doing upper" → never logged).
            set_session_state(user.id, "at_gym", said=(body or "")[:200])
            logger.info(f"Training day confirmed via freeform reply for {user.name}")
            threading.Thread(
                target=maybe_infer_training_days,
                args=(user.id,),
                daemon=True,
            ).start()

    # Check for goodnight signal — handle immediately, skip buffer
    # Never trigger during onboarding — user is answering questions, not signing off
    from zoneinfo import ZoneInfo as _ZI
    try:
        _gn_tz = _ZI(user.user_timezone or "America/Los_Angeles")
    except Exception:
        _gn_tz = _ZI("America/Los_Angeles")
    from datetime import datetime as _gn_dt
    if is_goodnight_signal(body, local_hour=_gn_dt.now(_gn_tz).hour) and (user.onboarding_step or 0) >= 3:
        from datetime import datetime, timedelta, timezone as _tz_store
        from zoneinfo import ZoneInfo
        wake_time = user.wake_time or "07:00"
        wake_h, wake_m = map(int, wake_time.split(":"))
        try:
            user_tz = ZoneInfo(user.user_timezone or "America/Los_Angeles")
        except Exception:
            user_tz = ZoneInfo("America/Los_Angeles")
        now_local = datetime.now(user_tz)
        wake_today = now_local.replace(hour=wake_h, minute=wake_m, second=0, microsecond=0)
        if now_local < wake_today:
            quiet_until = wake_today
        else:
            quiet_until = wake_today + timedelta(days=1)
        # Store as UTC so comparisons with datetime.now(utc) are consistent
        user.quiet_until = quiet_until.astimezone(_tz_store.utc).replace(tzinfo=None)
        session.commit()
        clear_session_state(user.id)

        import random
        response = random.choice([
            "Night. Get some real sleep.",
            "Sleep well. Talk tomorrow.",
            "Night, rest up.",
            "Get some rest. Hit me up in the morning.",
        ])
        send_sms(user.phone, response, user_id=user.id, message_type="goodnight")
        # Cancel any pending buffer so it doesn't flush after goodnight
        from message_buffer import cancel_buffer
        cancel_buffer(from_number)
        return get_twiml_response(), 200, {"Content-Type": "text/xml"}

    # Inbound buffer band (config.py; env-tunable). Two bands + the photo hold. The
    # old "momentum" logic (20–30 active / 90–150 fresh thread) was dead code: the
    # inbound is logged above, so "time since last inbound" was always seconds and the
    # 90–150 band never fired. Founder 2026-09-23: delete it, and shorter overall.
    # No-wait replies (config.NO_WAIT_REPLY_ENABLED; turn_gate.py): nothing is held — in
    # setup or after it, words or a photo. The turn starts at once and what the bands
    # protected is kept at the loop's gate instead — see message_buffer.Turn.
    from inbound_band import no_wait_for
    no_wait = no_wait_for(user.id)
    if no_wait:
        buffer_delay = (0, 0)
    elif (user.onboarding_step or 0) < 3:
        # Onboarding — one short answer at a time; just long enough to catch an
        # immediate double-text; the model turn adds the rest.
        buffer_delay = config.ONBOARDING_BUFFER_S
    else:
        # A text that reads complete (a question, a direct ask, terminal punctuation) is
        # the least likely to be half a thought → the shorter band; fragments keep the
        # full one (inbound_band.py has the 45-day numbers). A follow-up that misses the
        # short band is a continuation turn, never a lost text.
        from inbound_band import pick_reply_band
        buffer_delay = pick_reply_band(body)

    # A captionless photo is the strongest signal that a caption is coming (people
    # send the pic, then the words). Live 2026-09-15: the image flushed at 20s, the
    # caption landed the same second → two turns, two replies, two questions.
    # Hold a bare image longer so the words join it.
    # (No-wait: no hold here — the turn starts config.NO_WAIT_PHOTO_START_DELAY_S after the photo,
    # so a caption sent right behind it joins first; the model reads the photo meanwhile, and the
    # turn waits for a later caption at its gate, config.NO_WAIT_PHOTO_FLOOR_S.)
    # A file with no words is the same shape: the ask usually follows the PDF.
    if (image_data or file_markers) and not (body or "").strip() and not no_wait:
        buffer_delay = (max(buffer_delay[0], config.PHOTO_BUFFER_S[0]),
                        max(buffer_delay[1], config.PHOTO_BUFFER_S[1]))

    # A poll vote (inbound kinds step 7) is a complete answer: a tap, not the first of two
    # texts. Near-instant band — the reply is the whole point of having asked with a poll.
    if instant and not no_wait:
        buffer_delay = config.POLL_VOTE_BUFFER_S

    # Dots right after "Read": a reply IS coming from this point (every no-reply
    # branch returned above), so the bubble goes up now rather than at flush — but
    # only for a short wait; a long photo hold gets its dots at flush (as before).
    # Re-asserted at flush too — a buffer can outlive the client's indicator.
    if channel == "imessage" and buffer_delay[1] <= config.TYPING_ON_ARRIVAL_MAX_S:
        try:
            from typing_indicator import typing_start
            typing_start(user.id)
        except Exception:  # noqa: BLE001
            pass

    # Multi-image: image_data is the PRIMARY (first) image every single-image path
    # uses; images carries all of them (SMS/MMS and captions default to the one).
    if image_list is None:
        image_list = [image_data] if image_data else []

    # Buffer the message — AI call and SMS response happen after the delay
    buffer_message(
        phone=from_number,
        body=turn_body if turn_body is not None else body,
        user_id=user.id,
        message_type=message_type,
        image_url=image_data,
        images=image_list,
        documents=documents,
        process_callback=process_buffered_message,
        delay_override=buffer_delay,
        arrived_at=arrived_at,
        speculative=no_wait,
        row_id=_row_id,
    )

    # Return empty TwiML immediately — response comes later via the buffer
    return get_twiml_response(), 200, {"Content-Type": "text/xml"}


def _twilio_signature_ok():
    """True/False = the X-Twilio-Signature matches this request under our auth
    token; None = cannot check (no token configured). Validated against the URL
    Flask sees — ProxyFix (x_proto/x_host) has already restored the public
    scheme + host, so this is the URL Twilio signed. Never raises."""
    token = config.TWILIO_AUTH_TOKEN
    if not token:
        return None
    try:
        from twilio.request_validator import RequestValidator
        sig = request.headers.get("X-Twilio-Signature", "") or ""
        return bool(RequestValidator(token).validate(request.url, request.form.to_dict(), sig))
    except Exception as e:  # noqa: BLE001 — a validator crash must not take the rail down
        logger.error("TWILIO_SIG_CHECK_FAILED err=%s", e)
        return None


def _twilio_signature_gate():
    """Returns a 403 response when the signature is bad AND mode=enforce; else None.
    shadow logs the verdict and lets the request through (rollout evidence)."""
    mode = (config.TWILIO_SIGNATURE_MODE or "shadow").lower()
    if mode == "off":
        return None
    ok = _twilio_signature_ok()
    if ok is None:
        logger.warning("TWILIO_SIG skipped=no_auth_token mode=%s", mode)
        return None
    logger.info("TWILIO_SIG ok=%s mode=%s from=%s sid=%s", ok, mode,
                _last4(request.form.get("From", "")), request.form.get("MessageSid", ""))
    if not ok and mode == "enforce":
        return Response("forbidden", 403)
    return None


def _read_mms_media(user, from_number):
    """(image_url, image_data, documents, file_markers) for the first media item of this MMS, or
    (None, None, [], []). Called only for a sender who is a user (webhook)."""
    image_url, image_data, documents, file_markers = None, None, [], []
    if int(request.form.get("NumMedia", 0)) <= 0:
        return image_url, image_data, documents, file_markers
    image_url = request.form.get("MediaUrl0")
    logger.info(f"MMS image received from {from_number}: {image_url}")
    if not image_url:
        return image_url, image_data, documents, file_markers
    import requests as http_requests
    img_response = http_requests.get(image_url, auth=(config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN))
    if img_response.status_code != 200:
        logger.error(f"Failed to download Twilio image: {img_response.status_code}")
        return image_url, image_data, documents, file_markers
    import inbound_files
    if inbound_files.on(user) and inbound_files.is_pdf(img_response.content):
        # An MMS can carry a PDF too: a document the model reads, never a picture. Twilio gives the
        # media no name, so the marker says "file.pdf".
        block, fname, reason = inbound_files.read_pdf(img_response.content, "file.pdf", user_id=user.id)
        if block is not None:
            documents.append(block)
        file_markers.append(inbound_files.file_marker(fname, reason))
        return None, None, documents, file_markers
    # Decided from the bytes, not the header (image_normalize.py): a HEIC or a mislabeled jpeg
    # becomes a block the API accepts, or None → text-only turn with the stored [image attached] marker.
    from image_normalize import normalize_image
    image_data = normalize_image(img_response.content, img_response.headers.get("Content-Type"),
                                 name=image_url.rsplit("/", 1)[-1])
    return image_url, image_data, documents, file_markers


@app.route("/webhook", methods=["POST"])
def webhook():
    """Handle incoming SMS from Twilio. Buffers messages before processing."""
    arrived_at = _monotonic()   # the inbound band counts from HERE (message_buffer)
    # Authenticity first: a forged POST must not reach the pipeline (enforce) and
    # must be visible (shadow). See config.TWILIO_SIGNATURE_MODE.
    _denied = _twilio_signature_gate()
    if _denied is not None:
        return _denied
    from_number = request.form.get("From", "")
    body = request.form.get("Body", "").strip()
    # Twilio's idempotency key. Parsed up here so it's in scope for the release
    # in the except handler even if a crash happens before the claim.
    message_sid = request.form.get("MessageSid", "")

    logger.info(f"Incoming SMS from {from_number}: {body}")

    session = get_session()
    try:
        user = session.query(User).filter(User.phone == from_number).first()

        if not user:
            logger.warning(f"Unknown number: {from_number}")
            return get_twiml_response(
                "Hey! You're not signed up for Cued yet. "
                "Visit cued.fit to get started."
            ), 200, {"Content-Type": "text/xml"}

        # The media is fetched only now, once the sender is someone we know: a number that is not signed
        # up never makes us download or open what it attached.
        image_url, image_data, documents, file_markers = _read_mms_media(user, from_number)
        return _process_inbound(session, user, from_number, body, message_sid, image_url, image_data,
                                channel="sms", provider_sid=message_sid, arrived_at=arrived_at,
                                documents=documents, file_markers=file_markers)

    except Exception as e:
        # Twilio does NOT retry inbound-message webhooks on 5xx or read-timeout by
        # default — its default retry policy is connect-timeout only (verified
        # against Twilio's webhook connection-overrides docs). So a crash here
        # cannot self-heal via an automatic retry; the inbound is dropped. We:
        #   (a) log it at ERROR as WEBHOOK_DROPPED so the drop is OBSERVABLE, and
        #   (b) release the idempotency claim so that IF this sid is genuinely
        #       re-delivered (occasional duplicate deliveries do happen) or the
        #       user resends, it can be reprocessed instead of deduped against a
        #       pass that never finished.
        # (Returning 5xx would only help if Twilio were configured with an rp
        # override / fallback URL — a messaging-rail config decision, not code.)
        logger.error("WEBHOOK_DROPPED sid=%s from=%s err=%s",
                     message_sid, from_number, e, exc_info=True)
        release_message_sid(message_sid)
        return get_twiml_response("Something went wrong on my end — I'll be back shortly."), 200, {"Content-Type": "text/xml"}
    finally:
        session.close()




def _last4(handle: str) -> str:
    """Log-safe handle: never a full phone/email in logs."""
    return "…" + (handle or "")[-4:]


def _read_imessage_attachments(files, payload, user, raw_handle, provider_message_id):
    """(image_name, image_data, image_list, has_voice, documents, file_markers) for one inbound
    iMessage's attachment parts. Called only for a sender who is a user (internal_inbound).

    Pictures: EVERY attachment that normalizes to an image (a multi-attachment send, e.g. product
    front + nutrition label, arrives as one inbound; the sidecar forwards them all as attachment_N).
    Format is decided from the bytes (an iPhone camera photo arrives as image/heic and must become
    jpeg; live 2026-09-13), never from the declared mime, so an unreadable attachment leaves
    image_data None: the turn runs text-only and the stored marker still says a picture came.
    image_data is the first for single-image signals/paths; image_list carries all of them. Capped.

    Voice (inbound kinds step 5a): a memo (sidecar INBOUND_EXTRA_KINDS=voice) rides in as an audio/*
    part + kinds:["voice"]. It is NOT a picture: it never goes near Pillow or vision, and the stored
    row says a voice memo came.

    Files (inbound_files.py, when on for this person): a PDF, decided from the bytes, is a DOCUMENT
    the model reads; it never goes near Pillow and the stored row says a file came, never
    "[image attached]" (live 2026-11-28, user 51: an academic-summary PDF → "your pic didn't come
    through"). Any other file that is not a picture (a .docx, a video) gets a file marker with the
    plain reason it can't be opened. Off for this person: every part goes where it went before."""
    from image_normalize import normalize_image
    import inbound_files
    image_name, image_data, image_list = None, None, []
    documents, file_markers = [], []
    kinds = [str(k) for k in payload.get("kinds")] if isinstance(payload.get("kinds"), list) else []
    voice_count = 0
    cap = config.MAX_INBOUND_IMAGES if config.MULTI_IMAGE_ENABLED else 1
    files_on = inbound_files.on(user)
    for f in files:
        mime = (f.mimetype or "").lower()
        if mime.startswith("audio/"):
            voice_count += 1
            continue
        if not files_on:
            image_name = image_name or f.filename or "attachment"
            if len(image_list) >= cap:
                continue
            norm = normalize_image(f.read(), f.mimetype, name=f.filename)
            if norm is not None:
                image_list.append(norm)
            continue
        head = f.stream.read(1024)
        f.stream.seek(0)
        if inbound_files.is_pdf(head):
            if len(documents) >= config.MAX_INBOUND_PDFS:
                # Past the cap: named, never read.
                fname = inbound_files.clean_name(f.filename, "file.pdf")
                reason = f"more files than can be opened at once (limit {config.MAX_INBOUND_PDFS})"
            else:
                block, fname, reason = inbound_files.read_pdf(f.read(), f.filename, user_id=user.id)
                if block is not None:
                    documents.append(block)
            file_markers.append(inbound_files.file_marker(fname, reason))
            continue
        if len(image_list) >= cap:
            image_name = image_name or f.filename or "attachment"
            continue
        norm = normalize_image(f.read(), f.mimetype, name=f.filename)
        if norm is None and not mime.startswith("image/"):
            file_markers.append(inbound_files.file_marker(
                *inbound_files.unreadable_file(f.filename, mime, user_id=user.id)))
            continue
        image_name = image_name or f.filename or "attachment"
        if norm is not None:
            image_list.append(norm)
    image_data = image_list[0] if image_list else None
    # The sidecar gave up fetching the attachment bytes (Photon outage outlasted its inbound retry
    # window, or the attachment was over its size limit) and forwarded text-only with the count.
    # Keep the marker: the stored row must say a picture came, so the coach can say it didn't get it
    # (the ￼-failed-image guard) instead of "nothing came through".
    try:
        unavailable = int(payload.get("attachments_unavailable") or 0)
    except (TypeError, ValueError):
        unavailable = 0
    if unavailable > 0:
        logger.warning("IMESSAGE_INBOUND_ATTACHMENTS_UNAVAILABLE from=%s n=%d kinds=%s id=%s",
                       _last4(raw_handle), unavailable, kinds, provider_message_id)
        if "voice" in kinds:
            # The lost part was (at least) the memo. A memo + photo both lost in one
            # outage reads as a memo only — the words still land, the coach still says so.
            voice_count = voice_count or 1
        elif image_name is None:
            image_name = "attachment (unavailable)"
    return image_name, image_data, image_list, voice_count > 0, documents, file_markers


@app.route("/internal/inbound", methods=["POST"])
def internal_inbound():
    """Sidecar → Flask (Photon migration Phase 4B). One inbound iMessage, dispatched
    into the SAME pipeline as the Twilio webhook via _process_inbound.

    Private: X-Internal-Secret required, and a missing configured secret means
    CLOSED. Body is JSON, or multipart with a `payload` JSON field + attachment_N
    files (see spectrum-sidecar/README.md).

    Unknown phone → WARNING (last 4 only) + 200 + an unknown_inbounds row. 200,
    not 4xx: the sidecar must not retry, and this is the Business-tier trigger
    signal (someone texting the line who isn't a user) — a durable count, not a
    memory."""
    arrived_at = _monotonic()   # the inbound band counts from HERE (message_buffer)
    secret = config.INTERNAL_SHARED_SECRET
    if not secret or request.headers.get("X-Internal-Secret") != secret:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    # Refused before a byte of the body is read. The sidecar holds attachments under its own limits and
    # forwards an oversized one as "unavailable", so this is a request it does not build.
    if (request.content_length or 0) > config.INTERNAL_INBOUND_MAX_BYTES:
        logger.warning("INTERNAL_INBOUND_TOO_LARGE bytes=%s limit=%s", request.content_length,
                       config.INTERNAL_INBOUND_MAX_BYTES)
        return jsonify({"ok": False, "error": "too large"}), 413

    files = []
    if (request.content_type or "").startswith("multipart/form-data"):
        try:
            payload = json.loads(request.form.get("payload") or "")
        except ValueError:
            return jsonify({"ok": False, "error": "bad payload"}), 400
        files = [request.files[k] for k in sorted(request.files) if k.startswith("attachment_")]
    else:
        payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not str(payload.get("phone") or "").strip():
        return jsonify({"ok": False, "error": "expected {phone, text, provider_message_id, ...}"}), 400

    raw_handle = str(payload.get("phone")).strip()
    body = str(payload.get("text") or "").strip()
    provider_message_id = str(payload.get("provider_message_id") or "")
    reaction = payload.get("reaction") if isinstance(payload.get("reaction"), dict) else None
    # Inbound kinds step 7: a vote on a poll we sent (sidecar INBOUND_EXTRA_KINDS=poll_option).
    # `text` already names the pick; this is the structured copy (poll_id, option, selected).
    poll_vote = payload.get("poll") if isinstance(payload.get("poll"), dict) else None

    # Same E.164 shape the Twilio webhook receives. An Apple-ID email can never
    # match a phone-keyed User; it falls straight into the unknown path.
    if "@" in raw_handle:
        handle = raw_handle
    else:
        try:
            handle = _normalize_phone(raw_handle)
        except ValueError:
            return jsonify({"ok": False, "error": "bad phone"}), 400

    session = get_session()
    try:
        user = session.query(User).filter(User.phone == handle).first()
        if not user:
            logger.warning("IMESSAGE_UNKNOWN_INBOUND from=%s chars=%d attachments=%d",
                           _last4(handle), len(body), len(files))
            record_unknown_inbound(handle, "imessage", body)
            return jsonify({"ok": True, "known": False}), 200
        if reaction:
            # Phase 5: a 👍 on a per-exercise message marks its sets done. Any other one is kept on the text it
            # is on, and becomes a turn when it answers something (tapbacks.py).
            from workouts.session_ops import apply_tapback
            hit = apply_tapback(user.id, str(reaction.get("target_id") or ""), str(reaction.get("emoji") or ""))
            logger.info("IMESSAGE_REACTION_IN user=%s emoji=%s target=%s workout_hit=%s",
                        user.id, reaction.get("emoji"), str(reaction.get("target_id") or "")[:24], hit)
            # Layered wake model: a tapback is "they're on their phone" (it is not stored
            # as a Message row, so this stamp is its only trace). Fail-open.
            try:
                from wake_model import touch_last_active
                touch_last_active(user.id, signal="tapback")
            except Exception:  # noqa: BLE001
                pass
            # A tapback on a setup step is the answer to it: advance the sequence (live
            # 2026-10-13: 👍 on "connected…" → nothing until his quiet hours ended).
            stepped = None
            if not hit:
                try:
                    from setup_sequence import on_reaction as _setup_on_reaction
                    stepped = _setup_on_reaction(user.id)
                except Exception as e:  # noqa: BLE001 — never break the webhook
                    logger.warning("SETUP_SEQUENCE_REACTION_FAILED user=%s err=%s", user.id, e)
            import tapbacks
            answer = tapbacks.record(session, user.id, str(reaction.get("target_id") or ""), str(reaction.get("emoji") or ""))
            if answer and not hit and not stepped:
                logger.info("TAPBACK_TURN user=%s emoji=%s", user.id, reaction.get("emoji"))
                _process_inbound(session, user, handle, answer, provider_message_id, None, None,
                                 channel="imessage", provider_sid=provider_message_id, image_list=[],
                                 instant=True, arrived_at=arrived_at)
            return jsonify({"ok": True, "known": True, "reaction": True, "workout_hit": hit}), 200
        if poll_vote is not None:
            if poll_vote.get("selected") is False:
                # They un-tapped an option. Not a message; a re-tap (or a different pick) will
                # arrive as its own vote. Never a model turn.
                logger.info("POLL_UNVOTE_IN user=%s poll=%s option=%r", user.id,
                            str(poll_vote.get("poll_id") or "")[:24], str(poll_vote.get("option") or "")[:40])
                return jsonify({"ok": True, "known": True, "ignored": "poll_unvote"}), 200
            # The title comes from OUR row for that poll (provider_sid == poll_id), never from the
            # wire: iMessage polls have no title field (founder 2026-11-14: a person-to-person poll shows none either), so the sidecar's text may say
            # "" — and the open-poll gate matches a pick to its poll by title.
            # A poll the code asked in their language (language.py): the code below reads the pick in the English it asked in.
            try:
                import language as _language
                _code_vote = _language.vote_in_english(session, user.id, poll_vote)
            except Exception:  # noqa: BLE001
                _code_vote = poll_vote
            try:
                # A tap on the "how much do you eat" poll is their answer, stored by code (intake_from_logs.py).
                import intake_from_logs as _intake_from_logs
                _intake_from_logs.on_vote(session, user, _code_vote)
            except Exception as _e:  # noqa: BLE001 — the vote still reaches the coach as text
                logger.warning("INTAKE_POLL_HOOK_FAILED user=%s err=%s", user.id, _e)
            try:
                # A tap on the "plan around those calendars?" poll is their decision, applied by code (calendar_use.py).
                import calendar_use as _calendar_use
                _calendar_use.on_vote(session, user, _code_vote)
            except Exception as _e:  # noqa: BLE001 — the vote still reaches the coach as text
                logger.warning("CALENDAR_POLL_HOOK_FAILED user=%s err=%s", user.id, _e)
            from polls import vote_body
            body = vote_body(session, user.id, poll_vote, fallback=body)
            logger.info("POLL_VOTE_IN user=%s poll=%s option=%r", user.id,
                        str(poll_vote.get("poll_id") or "")[:24], str(poll_vote.get("option") or "")[:40])
            _process_inbound(session, user, handle, body, provider_message_id, None, None,
                             channel="imessage", provider_sid=provider_message_id, image_list=[],
                             instant=True, arrived_at=arrived_at)
            return jsonify({"ok": True, "known": True, "poll_vote": True}), 200
        # Attachments are opened only here, once the sender is someone we know (and not for a tapback
        # or a poll tap, which carry none): a number that is not signed up never has its files read.
        image_name, image_data, image_list, has_voice, documents, file_markers = _read_imessage_attachments(
            files, payload, user, raw_handle, provider_message_id)
        # Nothing to say and nothing attached — a presence event that slipped through.
        # An outage-lost attachment (image_name / has_voice set, files empty) is NOT empty:
        # the marker row must exist so the coach can say it didn't get it.
        if not body and not files and image_name is None and not has_voice:
            return jsonify({"ok": True, "known": True, "ignored": "empty"}), 200
        logger.info("Incoming iMessage from %s: %s%s", _last4(handle), body[:120],
                    " [voice memo]" if has_voice else "")
        _process_inbound(session, user, handle, body, provider_message_id, image_name, image_data,
                         channel="imessage", provider_sid=provider_message_id, image_list=image_list,
                         has_voice=has_voice, arrived_at=arrived_at,
                         reply_to_sid=str(payload.get("reply_to") or "") or None,
                         documents=documents, file_markers=file_markers)
        return jsonify({"ok": True, "known": True}), 200
    except Exception as e:
        # Unlike Twilio, the sidecar DOES retry 5xx (3 attempts). Release the claim
        # so the retry reprocesses instead of deduping against a pass that never
        # finished. Observable as INTERNAL_INBOUND_DROPPED either way.
        logger.error("INTERNAL_INBOUND_DROPPED id=%s from=%s err=%s",
                     provider_message_id, _last4(handle), e, exc_info=True)
        release_message_sid(provider_message_id)
        return jsonify({"ok": False, "error": "internal"}), 500
    finally:
        session.close()


_LIFT_KEYWORDS_RE = re.compile(r"\b(hit|lifted|sets?|reps|bench|squat|deadlift|press)\b")
# A lift text that REPORTS a session already over (or recites PRs) — the day's workout is
# confirmed, but they are not at the gym now. Live 2026-10-27 (user 77): "All time PRs: Bench:
# 185, squat: 3 plates. This morning I did 3x10 of 135 on bench…" at 11:41 → session_state
# at_gym until the 2h auto-expire; gym beats, the heartbeat and the session guards all read it.
_PAST_WORKOUT_REPORT_RE = re.compile(
    r"\b(?:this morning|earlier(?: today)?|yesterday|last night|last week|already (?:did|hit|went|lifted|trained)|"
    r"just got back|got back from|first day back|before class|all[- ]time|prs?|1rm|max(?:es)?|used to)\b", re.I)


def is_past_workout_report(body: str) -> bool:
    return bool(body) and bool(_PAST_WORKOUT_REPORT_RE.search(body))


_IMAGE_FOOD_RE = re.compile(r"\b(food|ate|eating|lunch|dinner|breakfast|meal|snack)\b")


def classify_message(body: str, has_image: bool = False) -> str:
    """Simple heuristic to classify incoming message type."""
    body_lower = body.lower().strip()

    # Image-based classification. Whole words: "ate" inside "late" made a class-schedule photo
    # a food_photo (live 2026-11-03, user 86: "frat stuff weekends late").
    if has_image:
        if _IMAGE_FOOD_RE.search(body_lower):
            return "food_photo"
        if any(kw in body_lower for kw in ["progress", "physique", "body", "mirror", "before", "after"]):
            return "progress_photo"
        if any(kw in body_lower for kw in ["form", "check", "technique", "posture"]):
            return "form_check"
        receipt_keywords = [
            "receipt", "grocery", "groceries", "shopping", "bought", "picked up",
            "tj's", "trader joe", "safeway", "target", "berkeley bowl",
            "grocery outlet", "costco",
        ]
        if any(kw in body_lower for kw in receipt_keywords):
            return "receipt_photo"
        # An image with no explicit food/progress/form/receipt caption is NOT assumed
        # to be food. Live 2026-09-27: a photo of an EZ curl bar (gym equipment) was
        # tagged food_photo. The label only stamps the outbound reply row (admin +
        # analytics) — no food path gates on it — so a neutral "image" is safe, and the
        # agent loop (which sees the photo) decides if it's food and logs it via
        # log_meal. Fail-safe to the old food_photo default when the flag is off.
        if config.NEUTRAL_IMAGE_TYPE_ENABLED:
            return "image"
        return "food_photo"  # legacy default assumption for images

    if body_lower in ("w", "workout", "send workout"):
        return "workout_request"
    if body_lower in ("m", "menu", "options", "swap"):
        return "meal_swap"
    if body_lower in ("1", "2", "3", "4", "5"):
        return "rating"
    # Whole words only. Live 2026-09-18/19 (user 32): "egg whITes" and "egg whITe"
    # matched "hit" as a substring, so a meal text became workout_log (at_gym state,
    # workout_confirmed on the day). "upSET", "imPRESSive" are the same class.
    if _LIFT_KEYWORDS_RE.search(body_lower):
        return "workout_log"
    return "freeform"


# ─── User Signup Endpoint ───────────────────────────
def _ensure_referral_code(user_id: int) -> None:
    """Every account gets its referral code at creation (referrals.py); never blocks signup."""
    try:
        import referrals
        if referrals.enabled():
            referrals.ensure_code(user_id)
    except Exception as e:  # noqa: BLE001
        logger.warning("REFERRAL_CODE_AT_SIGNUP_FAILED user=%s err=%s", user_id, e)


def _invite_opener(referral: dict | None, source: str | None) -> str | None:
    """Off an invite, Messages opens with "hey kate sent me" (invites.opening_text); None = the
    default opener. Never raises: the opt-in link matters more than what it is pre-filled with."""
    try:
        import invites
        return invites.opening_text(referral, source)
    except Exception as e:  # noqa: BLE001
        logger.warning("INVITE_OPENER_FAILED err=%s", e)
        return None


def _credit_referral(user_id: int, raw_code: str | None) -> dict | None:
    """The friend's code typed on the site's sign-up chat → referrals.credit_signup. Returns
    the small dict the success screen can show ({"credited", "referrer"}) or None."""
    if not raw_code:
        return None
    try:
        import referrals
        if not referrals.enabled():
            return None
        r = referrals.credit_signup(user_id, raw_code)
        return {"credited": bool(r.get("credited")), "referrer": r.get("referrer_name")}
    except Exception as e:  # noqa: BLE001
        logger.warning("REFERRAL_CREDIT_AT_SIGNUP_FAILED user=%s err=%s", user_id, e)
        return None


@app.route("/signup", methods=["GET"])
def signup_form():
    """Retired 2026-10-15: the backend no longer hosts a sign-up form. Old links land on
    the site's sign-up section."""
    return redirect(config.SITE_SIGNUP_URL, code=302)


def safe_int(val, default=None):
    try: return int(val) if val else default
    except (ValueError, TypeError): return default

def safe_float(val, default=None):
    try: return float(val) if val else default
    except (ValueError, TypeError): return default


@app.route("/signup", methods=["POST"])
@limiter.limit("3/minute;20/hour")
@signup_phone_limit
@signup_global_limit
def signup_submit():
    """Handle new user signup. Accepts form-encoded data (old form) or JSON (chat overlay).

    Locked down 2026-10-15 after a probe scripted this endpoint with SQL-injection
    strings as phone numbers (+1'OR'1'='1 …): the ORM made them inert, but each one
    became a users row + a Photon/Twilio send attempt. Same limiter as /waitlist,
    strict E.164 phone (as /waitlist), a real name, and no exception text to the client."""
    if not config.LEGACY_SIGNUP_ENABLED:
        logger.info("LEGACY_SIGNUP_REFUSED path=/signup json=%s", request.is_json)
        return jsonify({"status": "error",
                        "message": "This sign-up is retired. Text cued or sign up at cued.fit."}), 410
    session = get_session()
    try:
        # Support both form submissions and JSON from the chat overlay
        if request.is_json:
            d = request.get_json(silent=True) or {}
            def get(key, default=""):
                return d.get(key, default)
        else:
            def get(key, default=""):
                return request.form.get(key, default)

        # Normalize phone — strict: anything that isn't a real 10/11-digit US number or a
        # +E.164 is a 400, never a row. str() first: a JSON integer used to 500 here.
        try:
            phone = _normalize_phone(str(get("phone") or ""), strict=True)
        except ValueError as e:
            return jsonify({"status": "error", "message": str(e)}), 400
        name = str(get("name") or "").strip()
        if not name or len(name) > 100:
            return jsonify({"status": "error", "message": "Please enter your name."}), 400

        # Check SMS consent — JSON sends boolean true, form sends "on"/"skip"
        raw_consent = get("sms_consent")
        if request.is_json:
            sms_consent = raw_consent is True or raw_consent == "on"
            sms_skipped = raw_consent is False or raw_consent == "skip"
        else:
            sms_consent = raw_consent == "on"
            sms_skipped = raw_consent == "skip"

        if not sms_consent and not sms_skipped:
            return jsonify({"status": "error", "message": "You must agree to receive SMS messages to use Cued."})

        # Duplicate check. A returning user still gets their iMessage opt-in link
        # (a shared Photon user can't be messaged until they text the line once).
        existing = session.query(User).filter(User.phone == phone).first()
        if existing:
            import photon
            return jsonify({"status": "exists", "message": f"{existing.name} is already signed up!",
                            "imessage_link": photon.imessage_link(existing.photon_user_id)})

        # Goals: chat sends array, form sends comma-joined string
        goal_raw = get("goal", "general_fitness")
        if isinstance(goal_raw, list):
            goal_str = ",".join(goal_raw)
        else:
            goal_str = goal_raw or "general_fitness"

        user = User(
            phone=phone,
            name=name,
            age=safe_int(get("age")),
            gender=get("gender") or "prefer_not_to_say",
            experience=get("experience") or "none",
            goal=goal_str,
            biggest_obstacle=get("biggest_obstacle") or None,
            equipment=get("equipment") or "full_gym",
        )
        session.add(user)
        session.commit()
        _ensure_referral_code(user.id)

        # Photon shared-pool consent gate (live 2026-09-12, user 28): a new shared
        # user can't be MESSAGED until they text their assigned line once, so the
        # site needs the opt-in deep link IN this response. Provision synchronously
        # here (one Photon round trip, flag-gated + never raises); start_onboarding's
        # own call is then an idempotent no-op. A Photon failure just means no link.
        imessage_link = None
        hook_deferred = False
        if sms_consent:
            import photon
            try:
                if photon.provision_user(user.id):
                    imessage_link = photon.imessage_link_for_user(user.id)
            except Exception as e:  # noqa: BLE001 — never block signup on Photon
                logger.warning("PHOTON_PROVISION_SKIPPED user=%s err=%s", user.id, e)
            # iMessage-first (founder, 2026-09-14): with a link in hand the hook WAITS
            # for their choice — their first blue text triggers it on iMessage
            # (process_buffered_message), "I don't have an iPhone" sends it by SMS
            # (/signup/channel), and the scheduler falls back to SMS + link after
            # ONBOARDING_HOOK_FALLBACK_MINUTES. Without a link there's no choice to make.
            if imessage_link:
                hook_deferred = True
                logger.info("ONBOARDING_HOOK_DEFERRED user=%s — awaiting channel choice (fallback in %s min)",
                            user.id, config.ONBOARDING_HOOK_FALLBACK_MINUTES)
            else:
                start_onboarding(user)

        logger.info(f"New user signed up: {user.name} ({user.phone}) | SMS consent: {sms_consent} | source: {'json' if request.is_json else 'form'} | imessage_link: {'yes' if imessage_link else 'no'}")
        return jsonify({"status": "ok", "message": f"Welcome {user.name}!", "name": user.name,
                        "imessage_link": imessage_link, "hook_deferred": hook_deferred})

    except Exception as e:
        logger.error(f"Signup error: {e}", exc_info=True)
        return jsonify({"status": "error", "message": "Something went wrong. Try again in a minute."}), 500
    finally:
        session.close()


# ─── Channel choice from the signup success screen ───
@app.route("/signup/channel", methods=["POST"])
@limiter.limit("10/minute;60/hour")
@signup_phone_limit
def signup_channel():
    """"I don't have an iPhone" on the success screen: put the user on SMS and send
    the deferred hook now. JSON {phone, channel:"sms"}. Idempotent — a user whose
    hook already went out just has their channel flipped. Phone-keyed like
    /activate-sms; rate-limited. A pending WAITLISTER (the same button on the
    waitlist success screen) only gets the flip: their hook waits for activation,
    which then goes straight to SMS."""
    d = request.get_json(silent=True) or {}
    phone = str(d.get("phone") or "").strip()
    channel = str(d.get("channel") or "").strip().lower()
    if channel != "sms":
        return jsonify({"status": "error", "message": "channel must be 'sms'"}), 400
    try:
        phone = _normalize_phone(phone, strict=True)
    except ValueError as e:
        return jsonify({"status": "error", "message": str(e)}), 400
    session = get_session()
    try:
        user = session.query(User).filter(User.phone == phone).first()
        if not user:
            return jsonify({"status": "error", "message": "User not found."}), 404
        user.preferred_channel = "sms"  # photon_user_id stays: the link still works later
        session.commit()
        uid, step = user.id, (user.onboarding_step or 0)
        on_waitlist = user.waitlist_status == "pending"
    finally:
        session.close()
    sent = False
    if step == 0 and not on_waitlist:
        from onboarding_agent import send_onboarding_hook
        sent = send_onboarding_hook(uid, reason="no_iphone")
    logger.info("SIGNUP_CHANNEL user=%s channel=sms hook_sent=%s waitlist=%s", uid, sent, on_waitlist)
    return jsonify({"status": "ok", "channel": "sms", "hook_sent": sent, "waitlist": on_waitlist})


# ─── Workout card, Phase 0: static smoke page for the mini-app install test ───
CARD_TEST_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="light dark">
<title>bench</title>
<style>
  :root { color-scheme: light dark; }
  body { margin: 0; padding: 12px 14px 12px 14px; font-family: -apple-system, system-ui, sans-serif; font-size: 16px;
         width: 300px; box-sizing: border-box; background: transparent; }
  /* the Spectrum launcher's icon overlays the top-left ~36px of the card */
  h1 { padding-left: 40px; }
  h1 { font-size: 17px; font-weight: 600; margin: 0 0 8px; }
  label { display: flex; align-items: center; justify-content: space-between; min-height: 44px;
          padding: 0 4px; border-top: 1px solid rgba(128,128,128,.25); font-size: 16px; }
  label:first-of-type { border-top: 0; }
  input[type=checkbox] { width: 22px; height: 22px; }
</style></head>
<body>
<h1>bench 185 &times; 5{{ ' · v' ~ v if v else '' }}</h1>
<label>set 1 <input type="checkbox"{{ ' checked' if v else '' }}></label>
<label>set 2 <input type="checkbox"></label>
<label>set 3 <input type="checkbox"></label>
<label>set 4 <input type="checkbox"></label>
</body></html>"""


@app.route("/card/test", methods=["GET"])
def card_test_page():
    """Phase 0 smoke page: plain HTML, no JS, no auth. Sent as a live mini-app card
    (sidecar /send-card) to learn what a phone WITHOUT the Spectrum extension
    shows — the go/no-go for the whole card surface (GATE 0)."""
    v = (request.args.get("v") or "").strip()[:8]
    resp = make_response(render_template_string(CARD_TEST_HTML, v=v))
    resp.headers["Content-Type"] = "text/html; charset=utf-8"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/internal/card-test", methods=["POST"])
def card_test_send():
    """Phase 0 driver, secret-gated (same X-Internal-Secret as the sidecar), so the
    founder can run the install-flow experiment with plain curl:
      {"phone": "+1…", "action": "send"}                        → sends /card/test as a live card
      {"phone": "+1…", "action": "update", "card_session": {…}, "v": 2} → edits it in place
      {"phone": "+1…", "action": "send_stat", "kind": "rsf|macros|week", "mode"?: "live|image|static"} → a stat card
      {"phone": "+1…", "action": "update_stat", "kind": …, "card_session": {…}}     → re-render it in place
    Returns the sidecar's answer verbatim; a refusal (tier, extension) comes back as
    502 with Photon's text — that text IS the experiment's result."""
    if request.headers.get("X-Internal-Secret") != config.INTERNAL_SHARED_SECRET or not config.INTERNAL_SHARED_SECRET:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    d = request.get_json(silent=True) or {}
    phone = str(d.get("phone") or "").strip()
    action = str(d.get("action") or "send").lower()
    if not phone.startswith("+"):
        return jsonify({"ok": False, "error": "phone must be E.164"}), 400
    from photon_cards import send_card, update_card, CardError
    if action == "send_session":
        # A real session card (static layout, tap → overlay) for the founder's tests.
        from workouts.card import send_workout_card
        try:
            r = send_workout_card(int(d.get("session_id") or 0))
            return jsonify({"ok": True, **r})
        except CardError as e:
            return jsonify({"ok": False, "error": str(e)}), 502
        except (ValueError, TypeError) as e:
            return jsonify({"ok": False, "error": str(e)}), 400
    if action in ("send_stat", "update_stat"):
        # Stat cards (rsf / macros / week) to the user on this phone — the founder's
        # live-bubble retest before the coach sends them.
        from models import User
        from stat_cards import send_stat_card, update_stat_card, StatCardUnavailable, KINDS
        kind = str(d.get("kind") or "").lower()
        if kind not in KINDS:
            return jsonify({"ok": False, "error": f"kind must be one of {'|'.join(KINDS)}"}), 400
        s = get_session()
        try:
            u = s.query(User).filter(User.phone == phone).first()
            user_id = u.id if u else None
        finally:
            s.close()
        if not user_id:
            return jsonify({"ok": False, "error": "no user with that phone"}), 404
        live = None if d.get("live") is None else d.get("live") is not False
        mode = str(d.get("mode") or "").lower() or None
        try:
            if action == "send_stat":
                r = send_stat_card(user_id, kind, mode=mode, live=live)
            else:
                cs = d.get("card_session")
                if not isinstance(cs, dict) or not cs.get("id"):
                    return jsonify({"ok": False, "error": "update_stat needs card_session from the send"}), 400
                r = update_stat_card(user_id, kind, cs, mode=mode, live=live)
            return jsonify({"ok": True, **r})
        except StatCardUnavailable as e:
            return jsonify({"ok": False, "error": f"nothing true to show: {e}"}), 409
        except ValueError as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        except CardError as e:
            logger.warning("CARD_TEST_REFUSED phone_last4=%s action=%s err=%s", phone[-4:], action, e)
            return jsonify({"ok": False, "error": str(e)}), 502
    base = request.url_root.rstrip("/").replace("http://", "https://")
    url = f"{base}/card/test"
    # Optional same-origin override (e.g. a real /card/workout/<token> link) so a
    # Phase 2 session can be tested inside Messages before the Phase 3 coach tool.
    override = str(d.get("url") or "").strip().replace("http://", "https://", 1)
    if override:
        if not override.startswith(base + "/card/"):
            return jsonify({"ok": False, "error": "url must be a /card/ path on this host"}), 400
        url = override
    try:
        if action == "send":
            return jsonify({"ok": True, "url": url, **send_card(phone, url, live=d.get("live", True) is not False)})
        if action == "update":
            cs = d.get("card_session")
            if not isinstance(cs, dict) or not cs.get("id"):
                return jsonify({"ok": False, "error": "update needs card_session from the send"}), 400
            v = d.get("v", 2)
            update_card(phone, cs, f"{url}?v={v}")
            return jsonify({"ok": True, "url": f"{url}?v={v}"})
        return jsonify({"ok": False, "error": "action must be send|update|send_session|send_stat|update_stat"}), 400
    except CardError as e:
        logger.warning("CARD_TEST_REFUSED phone_last4=%s action=%s err=%s", phone[-4:], action, e)
        return jsonify({"ok": False, "error": str(e)}), 502


# ─── Activate SMS (for users who skipped consent) ───
@app.route("/activate-sms", methods=["POST"])
@limiter.limit("3/minute;20/hour")
@signup_phone_limit
@signup_global_limit
def activate_sms():
    """Activate SMS coaching for a user who signed up without consent.

    Public + unauthenticated, so (2026-10-15 lockdown) it is rate-limited, strict on
    the phone, and a no-op for anyone the coach has already texted: otherwise any
    stranger who knows a member's number could make Cued re-send the first text
    to them at will."""
    if not config.LEGACY_SIGNUP_ENABLED:
        logger.info("LEGACY_SIGNUP_REFUSED path=/activate-sms")
        return jsonify({"status": "error",
                        "message": "This endpoint is retired. Text cued or sign up at cued.fit."}), 410
    session = get_session()
    try:
        try:
            phone = _normalize_phone(str(request.form.get("phone") or ""), strict=True)
        except ValueError as e:
            return jsonify({"status": "error", "message": str(e)}), 400

        user = session.query(User).filter(User.phone == phone).first()
        if not user:
            return jsonify({"status": "error", "message": "User not found."})
        already = session.query(Message.id).filter(Message.user_id == user.id,
                                                   Message.direction == "out").first()
        if already is not None:
            logger.info("ACTIVATE_SMS_NOOP user=%s already_texted", user.id)
            return jsonify({"status": "ok", "name": user.name})

        start_onboarding(user)

        logger.info(f"SMS activated for existing user: {user.name} ({user.phone})")
        return jsonify({"status": "ok", "name": user.name})

    except Exception as e:
        logger.error(f"Activate SMS error: {e}", exc_info=True)
        return jsonify({"status": "error", "message": "Something went wrong. Try again in a minute."}), 500
    finally:
        session.close()


# ─── Site sign-up endpoint (historically the waitlist) ─────────────────────
def signup_device(user_agent: str | None) -> str | None:
    """'iphone' / 'android' / 'other' from the browser's own description of itself, None when it sent nothing."""
    ua = (user_agent or "").lower()
    if not ua:
        return None
    if "iphone" in ua:
        return "iphone"
    if "android" in ua:
        return "android"
    return "other"


@app.route("/waitlist", methods=["POST"])
@limiter.limit("3/minute;20/hour")
@signup_phone_limit
@signup_global_limit
def waitlist_signup():
    """
    Public sign-up from the site's chat (the "text cued" button). JSON-only.
    CORS-restricted to ALLOWED_ORIGINS (must be set to
    https://cued.fit,https://www.cued.fit in prod env).

    2026-10-15 (LIVE_SIGNUPS_ENABLED, default on): the waitlist is over. The row is
    created LIVE (waitlist_status None, activated_at now) and the coach's first text
    follows /signup's iMessage-first rules: with an opt-in link the hook is deferred
    (their "hey cued" tap sends it blue, "I don't have an iPhone" sends it by SMS,
    the scheduler falls back to SMS + link after ONBOARDING_HOOK_FALLBACK_MINUTES);
    without a link start_onboarding sends it now. The response carries
    `live: true` and `hook_deferred` so the success screen can say what happens
    next. A still-pending waitlister who signs up again is activated on the spot
    (same hook as admin activation, "ur spot's open"); an active user gets
    status=exists and their link back, nothing else.

    Flag off (rollback): the 2026-09-19 waitlist — pending row, no text; admin
    promotes via /admin/user/<id>/activate-waitlist, which sends the first text via
    start_onboarding.

    2026-09-19: the site's waitlist is the chat sign-up, so the body carries the
    same profile /signup takes (age, gender, goal, biggest_obstacle, experience,
    equipment, sms_consent) — stored on the pending row so the coach starts with
    it. The Photon line is provisioned here too (flag-gated, degrades to no link)
    and `imessage_link` comes back so the success screen can offer "Text me on
    iMessage": their tap opens the line while they wait (held by the gate in
    _process_inbound), and activation then goes blue first try.
    """
    if not request.is_json:
        return jsonify({"status": "error", "message": "Expected JSON body."}), 400
    data = request.get_json(silent=True) or {}

    name = (data.get("name") or "").strip()
    raw_phone = (data.get("phone") or "").strip()
    raw_email = (data.get("email") or "").strip() or None
    source = (data.get("source") or "").strip()[:40] or None
    timezone_str = (data.get("timezone") or "America/Los_Angeles").strip()[:50]
    referral_code = (str(data.get("referral_code") or "")).strip()[:32] or None   # a friend's code (referrals.py)

    # Validation
    if not name or len(name) > 100:
        return jsonify({"status": "error", "message": "Please enter your name."}), 400
    # "Where do I put the referral code" typed as the name → users.name 'Where', own code WHERE9060,
    # "hey Where" (live 2026-10-28, user 85). A question-shaped name is not a name.
    if getattr(config, "SIGNUP_NAME_SANITY_ENABLED", True) and _QUESTION_NAME_RE.search(name):
        logger.info("SIGNUP_NAME_REJECTED name=%r", name[:60])
        return jsonify({"status": "error",
                        "message": "That looks like a question, not a name. Please enter your first name — "
                                   "the referral code goes in its own field on the form."}), 400
    # The chat asks for the full name (kept in full_name — for us: admin, email).
    # `name` is what the coach SAYS ("yo {name}…" in the hook, every trigger
    # prompt, the transcript labels), so it is the first name only — enforced
    # here, whatever the client sent. Never the full name to the model.
    full_name = (str(data.get("full_name") or "").strip() or (name if " " in name else "")) or None
    if full_name and len(full_name) > 200:
        return jsonify({"status": "error", "message": "That name doesn't look right."}), 400
    name = name.split()[0]
    try:
        phone = _normalize_phone(raw_phone, strict=True)
    except ValueError as e:
        return jsonify({"status": "error", "message": str(e)}), 400
    if raw_email and not _looks_like_email(raw_email):
        return jsonify({"status": "error", "message": "That email doesn't look right."}), 400

    # Consent is the point of the list (we text them when their spot opens).
    raw_consent = data.get("sms_consent")
    if not (raw_consent is True or raw_consent == "on"):
        return jsonify({"status": "error",
                        "message": "You must agree to receive texts from Cued to join."}), 400

    # Profile — same shapes and defaults as /signup (goal: list or csv). Over-length
    # values are rejected, never truncated: a silently clipped enum is a wrong fact.
    goal_raw = data.get("goal")
    if isinstance(goal_raw, list):
        goal_str = ",".join(str(g).strip() for g in goal_raw if str(g).strip())
    else:
        goal_str = str(goal_raw).strip() if goal_raw else ""
    # Blank stays NULL — no defaults (2026-11-15). The site's form lets people skip
    # everything but name, number, occupation and consent; a defaulted row read as a
    # full-gym beginner with a general-fitness goal and onboarding never asked. Every
    # consumer falls back on read (macro_calculator, workouts/start, agent_loop…);
    # onboarding_agent._get_missing_fields asks these four first.
    profile = {
        "age": safe_int(data.get("age")),
        "gender": str(data.get("gender") or "").strip() or None,
        "goal": goal_str or None,
        "biggest_obstacle": str(data.get("biggest_obstacle") or "").strip() or None,
        "experience": str(data.get("experience") or "").strip() or None,
        "equipment": str(data.get("equipment") or "").strip() or None,
    }
    # Occupation + school (the site's "occupation?" row, 2026-11-14 — the founder is
    # building profiles by occupation and by school; non-students sign up too). Free
    # text as the site phrases it ("student at uc berkeley" / "nurse" / "student at
    # sjsu, works as barista"), so _assume_student / is_student / _is_berkeley_student
    # keep reading it; `school` on its own column for the profiles. Blank stays NULL —
    # never defaulted — so onboarding still asks what they do when the form didn't say.
    profile["occupation"] = str(data.get("occupation") or "").strip() or None
    profile["school"] = str(data.get("school") or "").strip() or None
    # The form's own choice and the job they typed (posted since 2026-11-14, dropped until
    # 2026-12-04), and the place the school resolves to. A kind the form never sends is ignored,
    # not an error: sign-up must not fail on a field the person never saw.
    import person
    profile["occupation_kind"] = person.clean_kind(data.get("occupation_kind"))
    profile["job"] = (str(data.get("job") or "").strip() or None) if profile["occupation_kind"] else None
    profile["place_id"] = person.place_for(profile["occupation_kind"], profile["school"])
    for col, cap in (("gender", 20), ("goal", 200), ("biggest_obstacle", 50),
                     ("experience", 20), ("equipment", 100), ("occupation", 200), ("school", 200), ("job", 200)):
        if profile[col] and len(profile[col]) > cap:
            return jsonify({"status": "error",
                            "message": f"That {col.replace('_', ' ')} doesn't look right."}), 400
    # Optional objective stats from the form (signup_stats.py: height, weight, days,
    # time, injuries, diet, restrictions, apps, steps). Every column filled here is
    # one the coach never has to ask for — user 47 texted "168 cm" to an extractor
    # that only knew feet and sat in onboarding for 27 turns.
    from signup_stats import stats_from_form
    stats, stats_err = stats_from_form(data)
    if stats_err:
        return jsonify({"status": "error", "message": stats_err}), 400
    profile.update(stats)

    session = get_session()
    try:
        existing = session.query(User).filter(User.phone == phone).first()
        if existing:
            # Log delta for manual admin reconciliation; do NOT mutate the row.
            # This protects against denial-of-modification: an unauthenticated
            # endpoint must never silently rewrite name/email on an existing row.
            logger.info(
                "WAITLIST_DUP phone=%s existing_name=%r existing_email=%r "
                "incoming_name=%r incoming_email=%r incoming_source=%r",
                phone, existing.name, existing.email or "—",
                name, raw_email or "—", source or "—",
            )
            import photon
            if existing.waitlist_status == "pending":
                if config.LIVE_SIGNUPS_ENABLED:
                    # Live now: a leftover waitlister signing up again is asking to
                    # start. Activate exactly like the admin button — status cleared,
                    # activated_at stamped, hook now (blue if they ever texted the
                    # line, else SMS + link via the consent-gate fallback). Their
                    # profile row is still not rewritten.
                    existing.waitlist_status = None
                    existing.activated_at = datetime.now(timezone.utc)
                    session.commit()
                    start_onboarding(session.get(User, existing.id), reason="waitlist_activate")
                    logger.info("SIGNUP_LIVE_ACTIVATED_PENDING user=%s phone=%s", existing.id, phone)
                    return jsonify({"status": "ok", "live": True, "hook_deferred": False,
                                    "imessage_link": None, "activated": True}), 200
                # Still pending: hand back their opt-in link (if provisioned) so a
                # re-submit can still open the line. The row itself is untouched.
                return jsonify({"status": "exists",
                                "message": "You're already on the waitlist.",
                                "imessage_link": photon.imessage_link(existing.photon_user_id)}), 200
            return jsonify({"status": "exists",
                            "message": "This number is already signed up.",
                            "live": True,
                            "imessage_link": photon.imessage_link(existing.photon_user_id)}), 200

        live = config.LIVE_SIGNUPS_ENABLED
        user = User(
            phone=phone,
            name=name,
            email=raw_email,
            signup_source=source,
            user_timezone=timezone_str,
            # Live: no marker, activated the moment they sign up (activated_at is
            # what the admin Adoption page counts). Waitlist mode: pending row.
            # User.active stays True (default) either way. The spec's request body
            # sends active=false but it's intent-level — the frontend never reads it
            # back. waitlist_status='pending' is the sole waitlist marker so
            # User.active can keep its eventual pause/block semantic.
            waitlist_status=None if live else "pending",
            activated_at=datetime.now(timezone.utc) if live else None,
            onboarding_step=0,
            full_name=full_name,
            **profile,
        )
        # The phone the form was filled in on, when the browser says (agent_loop.sms_thread_block): someone who
        # signs up on an iPhone and lands on SMS has an iPhone, and the coach should not need them to say so.
        _device = signup_device(request.headers.get("User-Agent"))
        if _device:
            user.features_introduced = {**(user.features_introduced or {}), "signup_device": _device}
        session.add(user)
        session.commit()
        uid = user.id
        _ensure_referral_code(uid)
        referral = _credit_referral(uid, referral_code)
        logger.info(
            "%s phone=%s name=%r source=%r email=%r goal=%r experience=%r form_stats=%s",
            "SIGNUP_LIVE_NEW" if live else "WAITLIST_NEW",
            phone, name, source or "—", raw_email or "—", profile["goal"], profile["experience"],
            sorted(stats) or "none",
        )
        # Provision the Photon line now (flag-gated, never raises) so the success
        # screen can offer "Text me on iMessage". A Photon failure (cap, creds) just
        # means no link; the row is saved either way.
        imessage_link = None
        try:
            import photon
            if photon.provision_user(uid):
                imessage_link = photon.imessage_link_for_user(uid, msg=_invite_opener(referral, source))
        except Exception as e:  # noqa: BLE001 — never block the sign-up on Photon
            logger.warning("PHOTON_PROVISION_SKIPPED user=%s err=%s", uid, e)
        if not live:
            # Waitlist: no hook — that waits for the admin; a pending user's texts
            # are held by the gate in _process_inbound.
            logger.info("WAITLIST_PROVISIONED user=%s imessage_link=%s", uid, "yes" if imessage_link else "no")
            return jsonify({"status": "ok", "imessage_link": imessage_link}), 200
        # Live: the coach's first text, by /signup's iMessage-first rules. With a
        # link the hook WAITS for their channel choice — their "hey cued" tap sends
        # it blue (process_buffered_message), "I don't have an iPhone" sends it by
        # SMS (/signup/channel), the scheduler falls back to SMS + link after
        # ONBOARDING_HOOK_FALLBACK_MINUTES. Without a link there's no choice to make.
        hook_deferred = bool(imessage_link)
        if hook_deferred:
            logger.info("ONBOARDING_HOOK_DEFERRED user=%s — awaiting channel choice (fallback in %s min)",
                        uid, config.ONBOARDING_HOOK_FALLBACK_MINUTES)
        else:
            start_onboarding(session.get(User, uid))
        logger.info("SIGNUP_LIVE_PROVISIONED user=%s imessage_link=%s hook_deferred=%s",
                    uid, "yes" if imessage_link else "no", hook_deferred)
        return jsonify({"status": "ok", "live": True, "imessage_link": imessage_link,
                        "hook_deferred": hook_deferred, "referral": referral}), 200
    except Exception as e:
        logger.error(f"/waitlist error: {e}", exc_info=True)
        return jsonify({"status": "error",
                        "message": "Something went wrong. Try again."}), 500
    finally:
        session.close()


# ─── Admin Dashboard — cost aggregations from token_usage ─────────────────
@app.route("/profile/<token>", methods=["GET"])
@limiter.limit("30/minute;300/hour")
def profile_read(token):
    """
    Read-only JSON behind the user's profile page (cued.fit/profile.html?t=…).
    The token is the HMAC link the coach texts them (profile_page.py) — a bad or
    tampered token is a plain 404, indistinguishable from a missing user, so the
    endpoint leaks nothing about which ids exist. CORS-restricted to
    ALLOWED_ORIGINS like /waitlist; never cached.
    """
    user_id = verify_profile_token(token)
    if user_id is None:
        return jsonify({"status": "error", "message": "That link isn't valid."}), 404
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return jsonify({"status": "error", "message": "That link isn't valid."}), 404
        payload = build_profile_payload(session, user)
    except Exception as e:
        logger.exception("PROFILE_READ_FAIL user=%s: %s", user_id, e)
        return jsonify({"status": "error", "message": "Couldn't load your profile right now."}), 500
    finally:
        session.close()
    resp = jsonify({"status": "ok", "profile": payload})
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _compute_cost_metrics(session):
    """
    Phase C1.5 — read token_usage and produce the measured-cost dict the
    Finances page consumes. Replaces the pre-C1.5 volume-based heuristic
    (total_sent * 0.006). UTC day bucket for v1 (see plan notes).

    Returns dict with keys: api_cost_today, api_cost_7d, api_cost_30d,
    run_rate_30d, cost_sonnet_7d, cost_haiku_7d, pct_sonnet, pct_haiku,
    cost_by_site (list of {site, calls, cost_usd, avg_cost_per_call}),
    cache_ratio, cache_saved_7d, cost_per_active_user_per_day,
    per_user_30d_cost (dict user_id -> sum_cost_usd).
    """
    from datetime import datetime, timezone, timedelta
    from sqlalchemy import func
    from models import TokenUsage

    now = datetime.now(timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    seven_days_ago = now - timedelta(days=7)
    thirty_days_ago = now - timedelta(days=30)

    def _sum_cost(since):
        v = (session.query(func.coalesce(func.sum(TokenUsage.cost_usd), 0.0))
             .filter(TokenUsage.created_at >= since)
             .scalar()) or 0.0
        return round(float(v), 4)

    api_cost_today = _sum_cost(today_start)
    api_cost_7d = _sum_cost(seven_days_ago)
    api_cost_30d = _sum_cost(thirty_days_ago)
    run_rate_30d = round((api_cost_7d / 7.0) * 30.0, 2) if api_cost_7d else 0.0

    # Model split — 7d
    model_rows = (session.query(TokenUsage.model,
                                func.coalesce(func.sum(TokenUsage.cost_usd), 0.0))
                  .filter(TokenUsage.created_at >= seven_days_ago)
                  .group_by(TokenUsage.model)
                  .all())
    model_split = {m: float(c or 0) for m, c in model_rows}
    cost_sonnet_7d = round(model_split.get("sonnet", 0.0), 4)
    cost_haiku_7d = round(model_split.get("haiku", 0.0), 4)
    model_total = cost_sonnet_7d + cost_haiku_7d
    pct_sonnet = round(cost_sonnet_7d / model_total * 100) if model_total > 0 else 0
    pct_haiku = round(cost_haiku_7d / model_total * 100) if model_total > 0 else 0

    # Per-site — 7d, ordered by cost desc
    site_rows = (session.query(
                    TokenUsage.site,
                    func.count(TokenUsage.id),
                    func.coalesce(func.sum(TokenUsage.cost_usd), 0.0),
                 )
                 .filter(TokenUsage.created_at >= seven_days_ago)
                 .group_by(TokenUsage.site)
                 .all())
    cost_by_site = sorted([
        {
            "site": s or "(unknown)",
            "calls": int(c or 0),
            "cost_usd": round(float(cost or 0), 4),
            "avg_cost_per_call": round(float(cost or 0) / c, 6) if c else 0.0,
        }
        for s, c, cost in site_rows
    ], key=lambda r: -r["cost_usd"])

    # Cache effectiveness — 7d
    cache_agg = (session.query(
                    func.coalesce(func.sum(TokenUsage.input_tokens), 0),
                    func.coalesce(func.sum(TokenUsage.cache_creation_input_tokens), 0),
                    func.coalesce(func.sum(TokenUsage.cache_read_input_tokens), 0),
                 )
                 .filter(TokenUsage.created_at >= seven_days_ago)
                 .one())
    inp_sum, cc_sum, cr_sum = (int(x or 0) for x in cache_agg)
    denom = inp_sum + cc_sum + cr_sum
    cache_ratio = round(cr_sum / denom * 100, 1) if denom > 0 else 0.0

    # $ saved by cache reads, weighted by per-model input rate
    model_cache_rows = (session.query(TokenUsage.model,
                                      func.coalesce(func.sum(TokenUsage.cache_read_input_tokens), 0))
                        .filter(TokenUsage.created_at >= seven_days_ago)
                        .group_by(TokenUsage.model)
                        .all())
    cache_saved_7d = 0.0
    for m, cr_tokens in model_cache_rows:
        if not m or not cr_tokens:
            continue
        in_rate = config.MODEL_PRICING.get(m, {}).get("input", 0.0)
        # Saving: would-have-paid (1.0 * in_rate) vs paid (0.10 * in_rate) per token
        cache_saved_7d += int(cr_tokens) * in_rate * (1 - config.CACHE_READ_MULTIPLIER) / 1_000_000
    cache_saved_7d = round(cache_saved_7d, 4)

    # Cost / active user / day — distinct users in token_usage over 7d
    active_user_count = (session.query(func.count(func.distinct(TokenUsage.user_id)))
                         .filter(TokenUsage.created_at >= seven_days_ago,
                                 TokenUsage.user_id.isnot(None))
                         .scalar()) or 0
    cost_per_active_user_per_day = (
        round(api_cost_7d / active_user_count / 7.0, 4) if active_user_count > 0 else 0.0
    )

    # Per-user spend over 30d
    per_user_rows = (session.query(TokenUsage.user_id,
                                   func.coalesce(func.sum(TokenUsage.cost_usd), 0.0))
                     .filter(TokenUsage.created_at >= thirty_days_ago,
                             TokenUsage.user_id.isnot(None))
                     .group_by(TokenUsage.user_id)
                     .all())
    per_user_30d_cost = {int(uid): round(float(c or 0), 4) for uid, c in per_user_rows}

    return {
        "api_cost_today": api_cost_today,
        "api_cost_7d": api_cost_7d,
        "api_cost_30d": api_cost_30d,
        "run_rate_30d": run_rate_30d,
        "cost_sonnet_7d": cost_sonnet_7d,
        "cost_haiku_7d": cost_haiku_7d,
        "pct_sonnet": pct_sonnet,
        "pct_haiku": pct_haiku,
        "cost_by_site": cost_by_site,
        "cache_ratio": cache_ratio,
        "cache_saved_7d": cache_saved_7d,
        "cost_per_active_user_per_day": cost_per_active_user_per_day,
        "per_user_30d_cost": per_user_30d_cost,
    }


# ─── Admin Dashboard ────────────────────────────────
RECENT_MESSAGES_SHOWN = 400     # newest messages sent to the page; the feeds reveal them 50 at a time


@app.route("/admin/classic")
def admin():
    """The classic metrics dashboard (was /admin until the 2026-12-16 console redesign; the
    new Home is admin_console.home). Its tabs deep-link: /admin/classic#retention."""
    from datetime import datetime, timedelta, timezone
    import pytz
    pst = pytz.timezone("America/Los_Angeles")
    session = get_session()
    try:
        now = datetime.now(timezone.utc)
        # "Today" on this page is the Pacific day (the console's clock). It was UTC midnight,
        # so from 4 pm Pacific "Active Today", meals today and workouts today all reset to zero.
        _local = now.astimezone(pst)
        today_start = pst.localize(datetime(_local.year, _local.month, _local.day)).astimezone(timezone.utc)

        def as_utc(dt):
            if dt is None:
                return None
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt

        def fmt_pst(dt):
            if not dt:
                return "—"
            dt = as_utc(dt)
            return dt.astimezone(pst).strftime("%b %d, %I:%M %p")
 
        # ── USER STATS ──
        # Split waitlist out so it doesn't skew the existing metrics. Pending
        # waitlist users live in the same table but are excluded from response
        # rate, dN_rate, total_users, etc. They get their own table in the
        # admin Waitlist tab.
        _all_users_raw = session.query(User).all()
        # Archived accounts (account_lifecycle): kept rows, released number. Their own
        # section — out of every metric, the Users table and the waitlist.
        archived_users = sorted(
            (u for u in _all_users_raw if u.archived_at),
            key=lambda u: u.archived_at, reverse=True,
        )
        pending_waitlist = sorted(
            (u for u in _all_users_raw if u.waitlist_status == "pending" and not u.archived_at),
            key=lambda u: u.created_at or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
        all_users = [u for u in _all_users_raw if u.waitlist_status is None and not u.archived_at]
        total_users = len(all_users)
        active_users = sum(1 for u in all_users if u.active)
        waitlist_count = len(pending_waitlist)
 
        # ── MESSAGE STATS ──
        all_messages = session.query(Message).all()
        total_sent = sum(1 for m in all_messages if m.direction == "out")
        total_received = sum(1 for m in all_messages if m.direction == "in")
        response_rate = round((total_received / total_sent * 100) if total_sent > 0 else 0)

        # ── TODAY'S ACTIVITY ──
        # Who texted in today, most recent first (founder, 2026-12-09: names under the card).
        _live_ids = {u.id: u for u in all_users}
        _texted_today = {}                       # user id → [texts today, last one]
        for m in all_messages:
            if m.direction == "in" and m.user_id in _live_ids and m.created_at and as_utc(m.created_at) >= today_start:
                row = _texted_today.setdefault(m.user_id, [0, as_utc(m.created_at)])
                row[0] += 1
                row[1] = max(row[1], as_utc(m.created_at))
        today_active = len(_texted_today)
        today_active_people = [
            {"id": uid, "name": ((_live_ids[uid].name or "").split(" ")[0] or f"#{uid}"), "texts": n,
             "at": last.astimezone(pst).strftime("%I:%M %p").lstrip("0")}
            for uid, (n, last) in sorted(_texted_today.items(), key=lambda kv: kv[1][1], reverse=True)]

        # ── RETENTION COHORTS ──
        d1_responded = 0
        for u in all_users:
            user_incoming = [m for m in all_messages if m.user_id == u.id and m.direction == "in"]
            if user_incoming:
                d1_responded += 1
        d1_rate = round((d1_responded / total_users * 100) if total_users > 0 else 0)

        def active_in_window(days):
            cutoff = now - timedelta(days=days)
            count = 0
            eligible = 0
            for u in all_users:
                if u.created_at and as_utc(u.created_at) <= cutoff:
                    eligible += 1
                    user_msgs = [m for m in all_messages
                                 if m.user_id == u.id
                                 and m.direction == "in"
                                 and as_utc(m.created_at) >= cutoff]
                    if user_msgs:
                        count += 1
                elif not u.created_at:
                    eligible += 1
            return count, eligible

        d7_active, d7_eligible = active_in_window(7)
        d14_active, d14_eligible = active_in_window(14)
        d30_active, d30_eligible = active_in_window(30)
        d7_rate = round((d7_active / d7_eligible * 100) if d7_eligible > 0 else 0)
        d14_rate = round((d14_active / d14_eligible * 100) if d14_eligible > 0 else 0)
        d30_rate = round((d30_active / d30_eligible * 100) if d30_eligible > 0 else 0)
        # Engaged-day retention (admin_engagement.py): same users + messages, a definition
        # that counts logged meals/sets/weigh-ins + unprompted presence, rendered beside the
        # legacy rows. Fail-open: a bug here must not take the whole dashboard down.
        try:
            from admin_engagement import engagement
            eng = engagement(session, all_users, all_messages, now=now)
        except Exception as e:  # noqa: BLE001
            logger.warning("ADMIN_ENGAGEMENT_FAILED err=%s", e)
            eng = {"today": {"engaged": 0, "core": 0, "pull": 0, "texted": 0}, "windows": [], "cohorts": [],
                   "daily": [], "weekly": [], "curves": [], "cohort_weeks": ["W0", "W1", "W2", "W4"],
                   "depth_days_per_week": "—", "depth_users": 0, "pull_rate": "—", "pull_days": 0,
                   "engaged_days": 0, "nudge_rate": "—", "nudges": 0, "nudges_answered": 0,
                   "presence_since": None, "window_days": 28, "gap_min": 30, "reply_min": 60}

        # ── RATINGS ──
        rating_counts = {1: 0, 2: 0, 3: 0, 4: 0, 5: 0}
        total_rating_sum = 0
        total_ratings = 0
        for m in all_messages:
            if m.direction == "in" and m.body and m.body.strip() in ["1", "2", "3", "4", "5"]:
                r = int(m.body.strip())
                rating_counts[r] += 1
                total_rating_sum += r
                total_ratings += 1
        avg_rating = round(total_rating_sum / total_ratings, 1) if total_ratings > 0 else 0
        max_rating_count = max(rating_counts.values()) if any(rating_counts.values()) else 1

        # ── MEAL STATS ──
        from models import Meal, WeightLog
        all_meals = session.query(Meal).all()
        total_meals = len(all_meals)
        meals_today = sum(1 for m in all_meals if as_utc(m.eaten_at) >= today_start)
        avg_meal_calories = round(
            sum(m.calories or 0 for m in all_meals) / total_meals
        ) if total_meals > 0 else 0
        total_weight_logs = session.query(WeightLog).count()

        # ── WORKOUT STATS ── (founder, 2026-11-19: "we don't have a workouts tracked metric")
        # `workouts` is the one ledger every path lands in: a card session mirrors into it
        # on close (session_ops), a text log writes it (log_workout), and "i'm at the gym"
        # with no sets writes it too (said_sessions). Soft-deleted rows excluded via active().
        from models import active as _active
        all_workouts = _active(session, Workout).all()
        total_workouts = len(all_workouts)
        workouts_today = sum(1 for w in all_workouts if w.date and as_utc(w.date) >= today_start)
        workouts_7d = sum(1 for w in all_workouts if w.date and as_utc(w.date) >= now - timedelta(days=7))

        # ── USER TABLE DATA ──
        users_data = []
        for u in all_users:
            user_msgs = [m for m in all_messages if m.user_id == u.id]
            user_incoming = [m for m in user_msgs if m.direction == "in"]
            msg_count = len(user_msgs)

            if user_incoming:
                last_msg = max(user_incoming, key=lambda m: m.created_at)
                last_active = fmt_pst(last_msg.created_at)
                days_inactive = (now - as_utc(last_msg.created_at)).days if last_msg.created_at else 99
            else:
                last_active = "Never"
                days_inactive = 99

            workout_count = sum(1 for w in all_workouts if w.user_id == u.id)
            meal_count = sum(1 for m in all_meals if m.user_id == u.id)

            user_ratings = [int(m.body.strip()) for m in user_incoming
                            if m.body and m.body.strip() in ["1", "2", "3", "4", "5"]]
            user_avg = round(sum(user_ratings) / len(user_ratings), 1) if user_ratings else "—"

            signed_up = fmt_pst(u.created_at) if u.created_at else "—"

            # Phase C1.5: real measured cost from token_usage (30d).
            # Populated post-loop from cost_metrics["per_user_30d_cost"].
            cost_usd = 0.0
            created_ts = int(u.created_at.timestamp()) if u.created_at else 0

            users_data.append({
                "id": u.id,
                "name": u.name,
                # Sign-up full name (users.full_name) — only the Waitlist tab showed it,
                # and live sign-ups never sit there (2026-10-27).
                "full_name": u.full_name if (u.full_name and u.full_name != u.name) else "",
                "phone": u.phone[-4:] if u.phone else "—",
                "signed_up": signed_up,
                "last_active": last_active,
                "msg_count": msg_count,
                "meal_count": meal_count,
                "workout_count": workout_count,
                "avg_rating": user_avg,
                "days_inactive": days_inactive,
                "onboarding_step": u.onboarding_step or 0,
                "cost_usd": cost_usd,
                "created_ts": created_ts,
            })

        # ── RECENT MESSAGES ──
        recent = sorted(all_messages, key=lambda m: m.created_at if m.created_at else now, reverse=True)[:RECENT_MESSAGES_SHOWN]
        user_map = {u.id: u.name for u in _all_users_raw}   # archived rows still own their messages/meals
        recent_messages_data = [{
            "time": fmt_pst(m.created_at),
            "user_name": user_map.get(m.user_id, "Unknown"),
            "user_id": m.user_id,
            "direction": m.direction,
            "body": m.body or "",
            "message_type": m.message_type or "—",
        } for m in recent]

        # ── RECENT MEALS (grouped by day) ──
        from itertools import groupby
        recent_meal_rows = sorted(all_meals, key=lambda m: m.eaten_at if m.eaten_at else now, reverse=True)[:60]

        recent_meals_data = [{
            "user_id": m.user_id,
            "user_name": user_map.get(m.user_id, "Unknown"),
            "eaten_at": fmt_pst(m.eaten_at),
            "description": m.description or "",
            "calories": m.calories or 0,
            "protein_g": m.protein_g or 0,
            "source": m.source or "text",
            "confidence": m.confidence or "medium",
        } for m in recent_meal_rows]

        grouped_meals = []
        for _, meals_iter in groupby(recent_meal_rows, key=lambda m: m.eaten_at.strftime("%Y-%m-%d") if m.eaten_at else "unknown"):
            meals_list = list(meals_iter)
            day_cals = sum(m.calories or 0 for m in meals_list)
            day_protein = sum(m.protein_g or 0 for m in meals_list)
            grouped_meals.append({
                "date": meals_list[0].eaten_at.strftime("%a %b %d") if meals_list[0].eaten_at else "Unknown",
                "total_calories": day_cals,
                "total_protein": round(day_protein),
                "count": len(meals_list),
                "meals": [{
                    "user_id": m.user_id,
                    "user_name": user_map.get(m.user_id, "Unknown"),
                    "time_only": m.eaten_at.strftime("%-I:%M %p") if m.eaten_at else "",
                    "description": m.description or "",
                    "calories": m.calories or 0,
                    "protein_g": m.protein_g or 0,
                    "source": m.source or "text",
                    "confidence": m.confidence or "medium",
                } for m in meals_list],
            })

        # Message type breakdown
        from collections import Counter
        type_counts = Counter(m.message_type or "unknown" for m in all_messages if m.direction == "out")
        total_typed = sum(type_counts.values()) or 1
        message_types_data = sorted([
            {"type": t, "count": c, "pct": round(c / total_typed * 100)}
            for t, c in type_counts.most_common(12)
        ], key=lambda x: -x["count"])

        # ── COSTS (Phase C1.5 — measured API from token_usage; Twilio volume estimate) ──
        cost_metrics = _compute_cost_metrics(session)
        total_msg_count = total_sent + total_received
        twilio_cost = round(total_msg_count * config.TWILIO_COST_PER_SEGMENT, 2)
        api_cost = cost_metrics["api_cost_30d"]
        total_cost = round(twilio_cost + api_cost, 2)
        cost_per_user = round(total_cost / active_users, 2) if active_users > 0 else 0
        cost_per_msg = round(total_cost / total_msg_count, 4) if total_msg_count > 0 else 0

        # Patch real per-user 30d cost into users_data (replaces the old heuristic
        # placeholder set inside the user loop).
        per_user_30d = cost_metrics["per_user_30d_cost"]
        for ud in users_data:
            ud["cost_usd"] = round(per_user_30d.get(ud["id"], 0.0), 2)

        # Waitlist tab data (Joined date in PST for admin readability).
        waitlist_data = []
        for wu in pending_waitlist:
            joined_str = "—"
            if wu.created_at:
                ts = wu.created_at if wu.created_at.tzinfo else wu.created_at.replace(tzinfo=timezone.utc)
                joined_str = ts.astimezone(pst).strftime("%b %d, %Y %I:%M %p PST")
            waitlist_data.append({
                "id": wu.id,
                "name": wu.name,
                "phone": wu.phone[-4:] if wu.phone else "—",
                "phone_full": wu.phone or "—",
                "email": wu.email or "—",
                "source": wu.signup_source or "—",
                "joined": joined_str,
                "timezone": wu.user_timezone or "—",
                # Profile from the sign-up chat (2026-09-19) + whether Activate goes blue.
                "full_name": wu.full_name or "—",
                "age": wu.age if wu.age is not None else "—",
                "gender": wu.gender or "—",
                "goal": (wu.goal or "").replace(",", ", ") or "—",
                "experience": wu.experience or "—",
                "equipment": wu.equipment or "—",
                "obstacle": wu.biggest_obstacle or "—",
                "channel": _waitlist_channel_state(wu),
            })

        # Archived tab (account_lifecycle): what is being kept, per account.
        from account_lifecycle import archived_counts
        archived_data = []
        for au in archived_users:
            c = archived_counts(session, au.id)
            archived_data.append({
                "id": au.id,
                "name": au.name,
                "phone": au.archived_phone[-4:] if au.archived_phone else "—",
                "archived": fmt_pst(au.archived_at),
                "signed_up": fmt_pst(au.created_at) if au.created_at else "—",
                "onboarding_step": au.onboarding_step or 0,
                **c,
            })

        return render_template_string(ADMIN_HTML,
            now=now.astimezone(pst).strftime("%b %d, %Y %I:%M %p PST"),
            total_users=total_users,
            active_users=active_users,
            total_sent=total_sent,
            total_received=total_received,
            response_rate=response_rate,
            avg_rating=avg_rating,
            total_ratings=total_ratings,
            today_active=today_active,
            today_active_people=today_active_people,
            total_meals=total_meals,
            meals_today=meals_today,
            avg_meal_calories=avg_meal_calories,
            total_weight_logs=total_weight_logs,
            total_workouts=total_workouts,
            workouts_today=workouts_today,
            workouts_7d=workouts_7d,
            d1_responded=d1_responded,
            d1_rate=d1_rate,
            d7_active=d7_active, d7_eligible=d7_eligible,
            d7_rate=d7_rate,
            d14_active=d14_active, d14_eligible=d14_eligible,
            d14_rate=d14_rate,
            d30_active=d30_active, d30_eligible=d30_eligible,
            d30_rate=d30_rate,
            eng=eng,
            users=users_data,
            rating_counts=rating_counts,
            max_rating_count=max_rating_count,
            recent_messages=recent_messages_data,
            recent_meals=recent_meals_data,
            grouped_meals=grouped_meals,
            message_types=message_types_data,
            twilio_cost=twilio_cost,
            api_cost=api_cost,
            total_cost=total_cost,
            cost_per_user=cost_per_user,
            cost_per_msg=cost_per_msg,
            # Phase C1.5 measured-cost vars
            api_cost_today=cost_metrics["api_cost_today"],
            api_cost_7d=cost_metrics["api_cost_7d"],
            api_cost_30d=cost_metrics["api_cost_30d"],
            run_rate_30d=cost_metrics["run_rate_30d"],
            cost_sonnet_7d=cost_metrics["cost_sonnet_7d"],
            cost_haiku_7d=cost_metrics["cost_haiku_7d"],
            pct_sonnet=cost_metrics["pct_sonnet"],
            pct_haiku=cost_metrics["pct_haiku"],
            cost_by_site=cost_metrics["cost_by_site"],
            cache_ratio=cost_metrics["cache_ratio"],
            cache_saved_7d=cost_metrics["cache_saved_7d"],
            cost_per_active_user_per_day=cost_metrics["cost_per_active_user_per_day"],
            # Waitlist
            waitlist=waitlist_data,
            waitlist_count=waitlist_count,
            # Archived (account_lifecycle)
            archived=archived_data,
            archived_count=len(archived_data),
        )
    finally:
        session.close()
 


# ─── Manual Send (admin override) ───────────────────
# Double-submit guard: live 2026-09-18 two identical "hey, just checking in" bubbles
# landed 1 ms apart from two POSTs (a double click / double form handler). The same
# (user, body) inside ADMIN_SEND_DEDUPE_SECONDS is a no-op, not a second text.
ADMIN_SEND_DEDUPE_SECONDS = 10
_admin_send_recent: dict = {}   # (user_id, body) -> monotonic seconds


def _admin_send_is_duplicate(user_id: int, body: str) -> bool:
    import time as _time
    now = _time.monotonic()
    for k, ts in list(_admin_send_recent.items()):
        if now - ts > ADMIN_SEND_DEDUPE_SECONDS:
            _admin_send_recent.pop(k, None)
    key = (user_id, body)
    if key in _admin_send_recent:
        return True
    _admin_send_recent[key] = now
    return False


@app.route("/admin/send", methods=["POST"])
def admin_send():
    """Manually send a message to a user (admin override for when AI messes up)."""
    session = get_session()
    try:
        user_id = int(request.form.get("user_id"))
        body = request.form.get("body", "").strip()
        user = session.get(User, user_id)
        if user and user.archived_at:
            return jsonify({"status": "error", "message": "User is archived — restore first."}), 400
        if user and body:
            if _admin_send_is_duplicate(user.id, body):
                logger.info("ADMIN_SEND_DUPLICATE user=%s body=%r (within %ss — not resent)",
                            user.id, body[:40], ADMIN_SEND_DEDUPE_SECONDS)
                return jsonify({"status": "duplicate"})
            send_sms(user.phone, body, user_id=user.id, message_type="admin")
            return jsonify({"status": "ok"})
        return jsonify({"status": "error"}), 400
    finally:
        session.close()


@app.route("/admin/targets/set", methods=["POST"])
def admin_targets_set():
    """Set someone's daily calories and/or protein by hand (hand_texts.set_by_hand). No range here: the coach's own
    tool has one, and this is the way past it. The coach is shown the number as set on purpose, and the nightly
    adjust and the plan step leave it alone. Form: user_id, calories, protein (either may be empty)."""
    import hand_texts
    try:
        user_id = int(request.form.get("user_id") or 0)
    except ValueError:
        return jsonify({"status": "error", "message": "User not found."}), 404
    if not hand_texts.enabled():
        return jsonify({"status": "error", "message": "HAND_TEXTS_STAND_ENABLED is off."}), 400
    out = hand_texts.set_by_hand(user_id, request.form.get("calories"), request.form.get("protein"))
    if out.get("error"):
        return jsonify({"status": "error", "message": out["error"]}), 400
    return jsonify({"status": "ok", **out})


@app.route("/admin/poll/send", methods=["POST"])
def admin_poll_send():
    """Send a poll to a user right now (inbound kinds step 8; the founder's live check that
    an iMessage poll renders in a 1:1 DM from the Photon line). Form: user_id, title,
    options = 'a | b | c' (pipe or newline separated, 2–POLL_MAX_OPTIONS), topic (optional). Bypasses the
    tool flag and the setup gate — not the archive guard, the channel router or the
    validation. Logged as message_type 'poll' like the coach's."""
    from polls import send_poll_to_user
    session = get_session()
    try:
        user = session.get(User, int(request.form.get("user_id") or 0))
        if not user:
            return jsonify({"status": "error", "message": "User not found."}), 404
        if user.archived_at:
            return jsonify({"status": "error", "message": "User is archived — restore first."}), 400
    finally:
        session.close()
    raw = (request.form.get("options") or "").replace("\n", "|")
    options = [o.strip() for o in raw.split("|") if o.strip()]
    out = send_poll_to_user(user.id, request.form.get("title") or "", options,
                            topic=request.form.get("topic") or None, source="admin")
    if not out.startswith("ok:"):
        return jsonify({"status": "error", "message": out}), 400
    logger.info("ADMIN_POLL_SENT user=%s title=%r", user.id, (request.form.get("title") or "")[:60])
    return jsonify({"status": "ok", "message": out})


@app.route("/admin/water-gif/send", methods=["POST"])
def admin_water_gif_send():
    """Send a water-break GIF to a user right now (founder preview, 2026-10-26: "send
    them to krla and ed, i want to see what they look like in action"). Bypasses
    WATER_GIF_ENABLED — not the channel router, the archive guard or opt-out. Form:
    user_id, name = one file in static/water, 'all' for every GIF in order (1.5 s
    apart), 'polished' for every file of the polished set (static/water/polished), 'clay'
    for the clay-mascot set in the format the user's channel gets (animated PNG on
    iMessage, GIF on SMS), one file of any set by name ('polished/water-ring.png',
    'clay/water-clay-sip.png'), or empty for the first. Logged as
    message_type 'admin' so the heartbeat and the ack window don't read a preview as a
    ping."""
    from water_gif import clay_files, gif_files, polished_files, send_gif
    session = get_session()
    try:
        user = session.get(User, int(request.form.get("user_id") or 0))
        if not user:
            return jsonify({"status": "error", "message": "User not found."}), 404
        if user.archived_at:
            return jsonify({"status": "error", "message": "User is archived — restore first."}), 400
        if getattr(user, "opted_out", False):
            return jsonify({"status": "error", "message": "User opted out."}), 400
        files = gif_files()
        polished = polished_files()
        if not files:
            return jsonify({"status": "error", "message": "No GIFs in static/water."}), 500
        name = (request.form.get("name") or "").strip()
        if name == "all":
            names = files
        elif name == "polished":
            if not polished:
                return jsonify({"status": "error", "message": "No polished set in static/water/polished."}), 404
            names = polished
        elif name == "clay":
            import sms as _sms
            names = clay_files(".png" if _sms._resolve_channel(user.id) == "imessage" else ".gif")
            if not names:
                return jsonify({"status": "error", "message": "No clay set in static/water/clay."}), 404
        elif name:
            known = files + polished + clay_files(".png") + clay_files(".gif")
            if name not in known:
                return jsonify({"status": "error", "message": "Unknown GIF.", "available": known}), 404
            names = [name]
        else:
            names = files[:1]
        import time as _time
        sent, failed = [], []
        for i, n in enumerate(names):
            if i:
                _time.sleep(1.5)
            (sent if send_gif(user, n, message_type="admin") else failed).append(n)
        status = "ok" if not failed else ("partial" if sent else "error")
        return jsonify({"status": status, "sent": sent, "failed": failed}), (200 if sent else 502)
    finally:
        session.close()


# ─── Activate Waitlist User (admin) ──────────────────────
@app.route("/admin/user/<int:user_id>/activate-waitlist", methods=["POST"])
def admin_activate_waitlist(user_id):
    """Promote a waitlisted user to active. Sends the first SMS via
    start_onboarding. Idempotent guard: returns 400 if user is not on
    the waitlist (already activated or never was on it)."""
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return jsonify({"status": "error", "message": "User not found."}), 404
        if user.waitlist_status != "pending":
            return jsonify({"status": "error",
                            "message": "User is not on the waitlist."}), 400
        user.waitlist_status = None
        user.activated_at = datetime.now(timezone.utc)
        session.commit()
        # Refresh from a new session so start_onboarding sees the committed state.
        fresh = session.get(User, user_id)
        # start_onboarding ONLY — the heartbeat is the proactive path now; there
        # is no per-user templated cron to register. The hook says "ur spot's open".
        start_onboarding(fresh, reason="waitlist_activate")
        logger.info("WAITLIST_ACTIVATE user_id=%s phone=%s name=%r",
                    fresh.id, fresh.phone, fresh.name)
        return jsonify({"status": "ok",
                        "message": f"{fresh.name} activated."}), 200
    except Exception as e:
        logger.error(f"/admin/user/{user_id}/activate-waitlist error: {e}",
                     exc_info=True)
        return jsonify({"status": "error",
                        "message": "Activation failed."}), 500
    finally:
        session.close()


# ─── Account lifecycle (admin): archive & restart / restore / delete forever ───
# The row-level work lives in account_lifecycle.py; these are the thin admin doors.
from account_lifecycle import purge_user_rows as _purge_user_rows  # noqa: E402  (remove-waitlist uses it)


def _lifecycle_response(fn, *args):
    from account_lifecycle import LifecycleError
    try:
        out = fn(*args)
    except LifecycleError as e:
        return jsonify({"status": "error", "message": e.message}), e.status
    return jsonify({"status": "ok", **out}), 200


@app.route("/admin/user/<int:user_id>/archive", methods=["POST"])
def admin_archive_user(user_id):
    """Archive & restart: keep every row under this id, release the number so the next
    sign-up from it starts from zero (account_lifecycle.archive_user). Sends nothing."""
    from account_lifecycle import archive_user
    return _lifecycle_response(archive_user, user_id)


@app.route("/admin/user/<int:user_id>/restore", methods=["POST"])
def admin_restore_user(user_id):
    """Undo an archive. 409 while another row holds the number."""
    from account_lifecycle import restore_user
    return _lifecycle_response(restore_user, user_id)


@app.route("/admin/user/<int:user_id>/delete-forever", methods=["POST"])
def admin_delete_user_forever(user_id):
    """Permanently delete a user (archived or active) and all their data. Requires the
    typed confirmation `confirm` = "DELETE" or the user id — wrong → 400, nothing
    touched. This is the ONLY hard-delete door for activated users (the old /delete
    route is gone); pending waitlisters still go through /remove-waitlist."""
    from account_lifecycle import delete_user_forever
    body = request.get_json(silent=True) or {}
    typed = request.form.get("confirm") or body.get("confirm") or ""
    return _lifecycle_response(delete_user_forever, user_id, typed)


@app.route("/admin/user/<int:user_id>/google-allowlisted", methods=["POST"])
def admin_google_allowlisted(user_id):
    """Founder added this user's Google account to the OAuth test-users list. Stamps
    google_allowlisted_at; connect_offers.sweep then texts the promised link. Accepts an
    optional `email` to set/correct the account at the same time."""
    from connect_offers import mark_allowlisted
    email = (request.form.get("email") or (request.get_json(silent=True) or {}).get("email") or "").strip() or None
    if not mark_allowlisted(user_id, email):
        return jsonify({"status": "error", "message": "No Google account on file for this user."}), 400
    return jsonify({"status": "ok"}), 200


@app.route("/admin/user/<int:user_id>/remove-waitlist", methods=["POST"])
def admin_remove_waitlist(user_id):
    """Drop a PENDING waitlister for good (spam, duplicate, changed their mind).
    Guarded to waitlist_status == 'pending' so the waitlist tab can never delete
    an activated user; those go through /delete from the Users tab. Sends
    nothing. Their Photon seat (if provisioned) is released back to the shared
    pool (best-effort) so the small pool doesn't fill with dropped sign-ups; a
    re-signup on the same number re-provisions via add_user."""
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return jsonify({"status": "error", "message": "User not found."}), 404
        if user.waitlist_status != "pending":
            return jsonify({"status": "error",
                            "message": "User is not on the waitlist."}), 400
        name, phone = user.name, user.phone
        photon_user_id = user.photon_user_id
        _purge_user_rows(session, user_id)
        session.delete(user)
        session.commit()
        logger.info("WAITLIST_REMOVE user_id=%s phone=%s name=%r", user_id, phone, name)
        # Release the shared-pool Photon seat (best-effort; never blocks the delete).
        import photon
        photon.deprovision_user(photon_user_id)
        return jsonify({"status": "ok", "message": f"{name} removed from the waitlist."}), 200
    except Exception as e:
        logger.error(f"/admin/user/{user_id}/remove-waitlist error: {e}", exc_info=True)
        return jsonify({"status": "error", "message": "Remove failed."}), 500
    finally:
        session.close()


@app.route("/admin/user/<int:user_id>/translate", methods=["POST"])
def admin_translate_thread(user_id):
    """"Show in English": translate this person's texts that have no English yet (admin_translate.py), then show
    the thread in English. Only the admin page reads the result; the coach and what is sent are untouched."""
    import admin_translate
    admin_translate.translate_thread(user_id)
    return redirect(f"/admin/user/{user_id}?en=1#conversation")


# ─── Admin User Detail ──────────────────────────────
@app.route("/admin/user/<int:user_id>")
def admin_user(user_id):
    """Per-user detail page — profile, metrics, meals, weight, conversation."""
    from datetime import datetime, timezone, timedelta
    import pytz
    from models import Meal, WeightLog
    pst = pytz.timezone("America/Los_Angeles")
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return "User not found", 404

        now = datetime.now(timezone.utc)

        def as_utc(dt):
            if dt is None: return None
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

        def fmt_pst(dt):
            if not dt: return "—"
            return as_utc(dt).astimezone(pst).strftime("%b %d, %I:%M %p")

        def fmt_date(dt):
            if not dt: return "—"
            return as_utc(dt).astimezone(pst).strftime("%b %d, %Y")

        # Messages
        messages = session.query(Message).filter(Message.user_id == user_id).order_by(Message.created_at).all()
        total_sent = sum(1 for m in messages if m.direction == "out")
        total_received = sum(1 for m in messages if m.direction == "in")
        response_rate = round((total_received / total_sent * 100) if total_sent > 0 else 0)

        msgs_data = [{
            "direction": m.direction,
            "body": m.body or "",
            "message_type": m.message_type or "—",
            "time": fmt_pst(m.created_at),
            # a send that never left our side (live 2026-12-12: Lin's "duplicate" hello was a failed
            # iMessage attempt drawn like a real bubble). Shown struck through with "failed".
            "failed": m.delivery_status == "failed",
            "channel": m.channel or "",
        } for m in messages]

        # "Show in English" (?en=1, admin_translate.py): the saved English beside each text that has one.
        en_view = request.args.get("en") == "1"
        en_shown = en_left = 0
        if en_view:
            try:
                import admin_translate
                english, en_left = admin_translate.for_page(session, messages)
                for m, d in zip(messages, msgs_data):
                    if m.id in english:
                        d["english"] = english[m.id]
                en_shown = len(english)
            except Exception as e:  # noqa: BLE001 — a translation read never takes the page down
                logger.warning("ADMIN_TRANSLATE_READ_FAILED user=%s err=%s", user_id, e)

        # Last active
        inbound = [m for m in messages if m.direction == "in"]
        if inbound:
            last_msg = max(inbound, key=lambda m: m.created_at)
            days_inactive = (now - as_utc(last_msg.created_at)).days
            last_active = fmt_pst(last_msg.created_at)
        else:
            days_inactive = 99
            last_active = "Never"

        # Activity over time — messages per day for last 30 days
        activity = {}
        for m in messages:
            if m.created_at:
                d = as_utc(m.created_at).astimezone(pst).strftime("%Y-%m-%d")
                activity[d] = activity.get(d, 0) + 1
        activity_days = []
        for i in range(29, -1, -1):
            d = (now - timedelta(days=i)).astimezone(pst).strftime("%Y-%m-%d")
            activity_days.append({"date": d, "count": activity.get(d, 0)})

        # Meals
        meals = session.query(Meal).filter(Meal.user_id == user_id).order_by(Meal.eaten_at.desc()).all()
        total_meals = len(meals)
        total_calories_logged = sum(m.calories or 0 for m in meals)
        total_protein_logged = sum(m.protein_g or 0 for m in meals)
        meals_data = [{
            "eaten_at": fmt_pst(m.eaten_at),
            "description": m.description or "",
            "calories": m.calories or 0,
            "protein_g": m.protein_g or 0,
            "carbs_g": m.carbs_g or 0,
            "fat_g": m.fat_g or 0,
            "source": m.source or "text",
            "log_type": m.log_type or "—",
            "confidence": m.confidence or "medium",
            "notes": m.notes or "",
        } for m in meals]

        # Weight logs
        weight_logs = session.query(WeightLog).filter(WeightLog.user_id == user_id).order_by(WeightLog.weighed_at.desc()).all()
        weight_data = [{
            "weighed_at": fmt_pst(w.weighed_at),
            "weight_lbs": w.weight_lbs,
            "notes": w.notes or "",
        } for w in weight_logs]
        weight_change = None
        if len(weight_logs) >= 2:
            weight_change = round(weight_logs[0].weight_lbs - weight_logs[-1].weight_lbs, 1)

        # Daily logs
        daily_logs = session.query(DailyLog).filter(DailyLog.user_id == user_id).order_by(DailyLog.date.desc()).limit(30).all()
        daily_logs_data = [{
            "date": fmt_date(dl.date),
            "sleep_hours": dl.sleep_hours or "—",
            "energy_level": dl.energy_level or "—",
            "daily_rating": dl.daily_rating or "—",
            "workout_confirmed": dl.workout_confirmed,
        } for dl in daily_logs]

        # Workouts (2026-12-17): replaced the "Avg Rating" card, which averaged any inbound text
        # that happened to be exactly "1".."5" — a daily check-in rating long since retired.
        from models import active as _active
        _wk = _active(session, Workout, user_id=user_id)
        workouts_total = _wk.count()
        workouts_7d = _wk.filter(Workout.date >= datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=7)).count()

        # Measured API cost (2026-12-17): the card was a guess from message counts
        # ((sent+received)*0.015 + sent*0.006) and disagreed with the People table's measured spend.
        from sqlalchemy import func as _f
        from models import TokenUsage as _TU
        _cost = lambda since=None: float(session.query(_f.coalesce(_f.sum(_TU.cost_usd), 0.0))
                                         .filter(_TU.user_id == user_id, *( [_TU.created_at >= since] if since else []))
                                         .scalar() or 0)
        cost_30d = round(_cost(datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=30)), 2)
        cost_all = round(_cost(), 2)
        # Who writes for them (openai_bridge.py): the people in OPENAI_USER_IDS get replies and check-ins from an
        # OpenAI model, paid from credits; the share of their spend that came from there is shown beside the total.
        import openai_bridge as _oa
        from cost_tracking import provider as _provider
        answered = _oa.answers(user_id)
        cost_openai_30d = round(sum(float(c or 0) for m, c in session.query(_TU.model, _f.sum(_TU.cost_usd)).filter(
            _TU.user_id == user_id, _TU.created_at >= datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=30))
            .group_by(_TU.model).all() if _provider(m) == "OpenAI"), 2)

        # Onboarding label
        step_labels = {0: "Not started", 1: "Hook sent", 2: "Collecting", 3: "Complete"}
        onboarding_label = step_labels.get(user.onboarding_step or 0, f"Step {user.onboarding_step}")

        # Google account / OAuth test-users allowlist state (connect_offers.py)
        from connect_offers import allowlist_state
        google_state = allowlist_state(user, session) if config.GOOGLE_OAUTH_TESTING_MODE else "published"

        # Their last-28-day numbers beside the typical user's (admin_insights, 2026-12-13).
        try:
            from admin_insights import person_averages
            averages = person_averages(session, user_id)
        except Exception as e:  # noqa: BLE001 — a metrics bug never takes the page down
            logger.warning("ADMIN_PERSON_AVERAGES_FAILED user=%s err=%s", user_id, e)
            averages = None

        import admin_shell
        from markupsafe import Markup as _Markup
        return render_template_string(USER_DETAIL_HTML,
            shell_head=admin_shell.head_html(user.name or f"#{user.id}"),
            shell_nav=admin_shell.nav_html("people"),
            shell_top=admin_shell.topline_html(),
            shell_js=_Markup(admin_shell.SHELL_JS),
            averages=averages,
            user=user,
            messages=msgs_data,
            en_view=en_view,
            en_shown=en_shown,
            en_left=en_left,
            total_sent=total_sent,
            total_received=total_received,
            response_rate=response_rate,
            last_active=last_active,
            days_inactive=days_inactive,
            activity_days=activity_days,
            meals=meals_data,
            total_meals=total_meals,
            total_calories_logged=total_calories_logged,
            total_protein_logged=total_protein_logged,
            weight_logs=weight_data,
            weight_change=weight_change,
            daily_logs=daily_logs_data,
            workouts_total=workouts_total,
            workouts_7d=workouts_7d,
            cost_30d=cost_30d,
            cost_all=cost_all,
            cost_openai_30d=cost_openai_30d,
            answered=answered,
            onboarding_label=onboarding_label,
            signed_up=fmt_date(user.created_at),
            profile_link=profile_url(user),
            coach_memory=build_memory_block(user, "admin"),
            google_state=google_state,
            archived=bool(user.archived_at),
            archived_at=fmt_pst(user.archived_at) if user.archived_at else None,
            archived_phone_last4=(user.archived_phone or "")[-4:] or "—",
        )
    finally:
        session.close()


USER_DETAIL_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
{{ shell_head }}
<style>
/* colours, type and the sidebar come from admin_shell (2026-12-16); this sheet is the page's own layout */

/* Header */
.header{padding:20px 32px 0;border-bottom:1px solid var(--border);background:var(--bg2)}
.back{font-size:12px;color:var(--text3);display:inline-flex;align-items:center;gap:5px;margin-bottom:14px}
.header-top{display:flex;align-items:flex-end;justify-content:space-between;padding-bottom:0}
.user-title h1{font-size:24px;font-weight:600;letter-spacing:-.3px}
.user-title .meta{font-size:12px;color:var(--text3);margin-top:3px}
.status-badge{font-size:12px;font-weight:500;padding:3px 10px;border-radius:999px;background:var(--accent-soft);color:var(--accent)}
.pactions{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.brain .section{margin-bottom:28px}.brain .table-wrap{overflow-x:auto}.brain td{font-size:12.5px;color:var(--text2)}
.brain .explain{font-size:13px;color:var(--text3);line-height:1.5;max-width:760px}
.crumb{font-size:13px;color:var(--text3);margin-bottom:12px}.crumb a{color:var(--text3)}.crumb a:hover{color:var(--accent)}
.tab.link{margin-left:auto;color:var(--text3)}
.bubble.failed{background:transparent!important;color:var(--red)!important;border:1px dashed color-mix(in srgb,var(--red) 55%,transparent)!important;text-decoration:line-through;text-decoration-color:color-mix(in srgb,var(--red) 45%,transparent)}
.bubble-meta .fl{color:var(--red);font-weight:600}
.bubble-meta .tr{color:var(--accent);font-weight:600}
.bubble details.orig{margin-top:6px;font-size:12px;opacity:.85}
.bubble details.orig summary{cursor:pointer;font-size:11px}
.en-bar{padding:10px 16px;border-bottom:1px solid var(--border);display:flex;gap:10px;align-items:center;font-size:12px;color:var(--text3)}
.en-bar form{display:inline;margin:0}
.en-bar button{background:var(--surface);color:var(--text);border:1px solid var(--border);border-radius:8px;padding:5px 12px;font-size:12px;cursor:pointer}
.en-bar a{color:var(--text3)}

/* Tabs */
.tabs{display:flex;gap:0;margin-top:16px}
.tab{padding:10px 18px;font-size:13px;font-weight:500;color:var(--text3);cursor:pointer;border-bottom:2px solid transparent;transition:all .15s}
.tab:hover{color:var(--text)}
.tab.active{color:var(--text);border-bottom-color:var(--accent)}

/* Content */
.content{padding:24px 32px 48px;max-width:1100px}
.tab-pane{display:none}
.tab-pane.active{display:block}

/* Stat cards */
.stats-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:12px;margin-bottom:24px}
.stat-card{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:14px 16px}
.stat-label{font-size:11px;color:var(--text3);margin-bottom:6px}
.stat-value{font-size:24px;font-weight:600;letter-spacing:-.5px}
.stat-sub{font-size:11px;color:var(--text3);margin-top:3px}

/* Activity heatmap */
.heatmap-wrap{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:16px 20px;margin-bottom:24px}
.heatmap-title{font-size:12px;color:var(--text3);margin-bottom:12px}
.heatmap{display:flex;gap:4px;align-items:flex-end;height:48px}
.heatmap-bar{flex:1;border-radius:3px 3px 0 0;min-height:4px;transition:opacity .15s;cursor:default}
.heatmap-bar:hover{opacity:.7}

/* Tables */
.table-wrap{background:var(--card);border:1px solid var(--border);border-radius:10px;overflow:hidden;margin-bottom:20px}
.table-header{padding:14px 16px;border-bottom:1px solid var(--border);display:flex;align-items:center;justify-content:space-between}
.table-header span{font-size:13px;font-weight:600;color:var(--text2)}
.table-header .count{font-size:12px;color:var(--text3)}
table{width:100%;border-collapse:collapse}
th{font-size:11px;font-weight:600;color:var(--text3);padding:10px 16px;text-align:left;border-bottom:1px solid var(--border)}
td{font-size:13px;color:var(--text);padding:10px 16px;border-bottom:1px solid var(--border)}
tr:last-child td{border-bottom:none}
tr:hover td{background:var(--surface)}

/* Profile grid */
.profile-grid{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-bottom:20px}
.profile-section{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:16px 20px}
.profile-section h3{font-size:11px;font-weight:600;color:var(--text3);margin-bottom:14px}
.prow{display:flex;justify-content:space-between;align-items:center;padding:7px 0;border-bottom:1px solid var(--border)}
.prow:last-child{border-bottom:none}
.prow .pl{font-size:12px;color:var(--text3)}
.prow .pv{font-size:13px;color:var(--text);text-align:right;max-width:60%}
.confirmed-tag{font-size:10px;color:var(--green);margin-left:6px;font-weight:600}
.memory-box{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:16px 20px;margin-bottom:20px}
.memory-box h3{font-size:11px;font-weight:600;color:var(--text3);margin-bottom:10px}
.memory-box p{font-size:13px;color:var(--text2);line-height:1.6;white-space:pre-wrap}

/* Conversation */
.convo-wrap{background:var(--card);border:1px solid var(--border);border-radius:10px;overflow:hidden}
.messages{padding:16px;display:flex;flex-direction:column;gap:10px;max-height:560px;overflow-y:auto}
.msg-row{display:flex;flex-direction:column}
.msg-row.out{align-items:flex-end}
.msg-row.in{align-items:flex-start}
.bubble{max-width:78%;padding:10px 14px;border-radius:14px;font-size:13px;line-height:1.55;word-break:break-word}
.bubble.out{background:var(--accent);color:#fff;border-radius:14px 14px 4px 14px}
.bubble.in{background:var(--surface);color:var(--text);border-radius:14px 14px 14px 4px;border:1px solid var(--border)}
.bubble-meta{font-size:10px;color:var(--text3);margin-top:3px}
.send-wrap{padding:14px 16px;border-top:1px solid var(--border);display:flex;gap:8px}
.send-wrap textarea{flex:1;background:var(--surface);border:1px solid var(--border);border-radius:8px;color:var(--text);padding:9px 12px;font-size:13px;font-family:inherit;resize:none}
.send-wrap textarea:focus{outline:none;border-color:var(--accent)}
.send-wrap button{background:var(--accent);color:#fff;border:none;border-radius:8px;padding:9px 18px;font-size:13px;font-weight:600;cursor:pointer;white-space:nowrap}
.send-wrap button:hover{opacity:.88}

/* Badges */
.badge{display:inline-block;font-size:10px;font-weight:600;padding:2px 7px;border-radius:10px}
.badge.photo{background:rgba(124,110,255,.2);color:var(--accent)}
.badge.text{background:rgba(48,209,88,.15);color:var(--green)}
.badge.high{background:rgba(48,209,88,.15);color:var(--green)}
.badge.medium{background:rgba(255,214,10,.15);color:var(--yellow)}
.badge.low{background:rgba(255,69,58,.15);color:var(--red)}

/* Weight chart */
.weight-list{display:flex;flex-direction:column;gap:0}

@media(max-width:700px){
  .profile-grid{grid-template-columns:1fr}
  .stats-grid{grid-template-columns:repeat(2,1fr)}
  .content{padding:16px}
}
</style>
</head>
<body><div class="shell">{{ shell_nav }}<div class="main">{{ shell_top }}

<div class="header">
  <div class="crumb"><a href="/admin/people">People</a> / {{ user.name }}</div>
  {% if archived %}
  <div id="archivedBanner" style="margin:12px 0 4px;padding:12px 16px;border-radius:10px;border:1px solid rgba(255,214,10,.35);background:rgba(255,214,10,.08);display:flex;align-items:center;gap:14px;flex-wrap:wrap">
    <span style="font-size:11px;font-weight:700;letter-spacing:1.5px;color:var(--yellow)">ARCHIVED</span>
    <span style="font-size:13px;color:var(--text2)">since {{ archived_at }} &nbsp;·&nbsp; number released (was ···{{ archived_phone_last4 }}) &nbsp;·&nbsp; every row kept under id {{ user.id }} &nbsp;·&nbsp; no sweeps, no sends</span>
    <span style="margin-left:auto;display:flex;gap:8px">
      <button onclick="restoreUser({{ user.id }}, '{{ user.name|replace("'","\\'") }}')" style="font-size:12px;padding:5px 12px;border-radius:8px;border:none;background:var(--accent);color:#fff;font-weight:600;cursor:pointer">Restore</button>
      <button onclick="deleteForever({{ user.id }}, '{{ user.name|replace("'","\\'") }}')" style="font-size:12px;padding:5px 12px;border-radius:8px;border:none;background:rgba(255,69,58,.15);color:var(--red);font-weight:600;cursor:pointer">Delete forever</button>
    </span>
  </div>
  <script>
  async function restoreUser(uid, name){
    if (!confirm('Restore ' + name + ' (id ' + uid + ')? Their number goes back on this account. Refused while another account holds it.')) return;
    const r = await fetch('/admin/user/' + uid + '/restore', {method:'POST'});
    const d = await r.json().catch(() => ({}));
    if (r.ok) location.reload(); else alert(d.message || 'Restore failed.');
  }
  async function deleteForever(uid, name){
    const typed = prompt('PERMANENTLY delete ' + name + ' (id ' + uid + ') and ALL their data? This cannot be undone.\n\nType DELETE to confirm:');
    if (typed === null) return;
    const r = await fetch('/admin/user/' + uid + '/delete-forever', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({confirm: typed})});
    const d = await r.json().catch(() => ({}));
    if (r.ok) window.location.href = '/admin'; else alert(d.message || 'Delete refused.');
  }
  </script>
  {% endif %}
  <div class="header-top">
    <div class="user-title">
      <h1>{{ user.name }}</h1>
      {% if (user.full_name and user.full_name != user.name) or user.email %}
      <div class="meta">{% if user.full_name and user.full_name != user.name %}{{ user.full_name }}{% endif %}{% if user.full_name and user.full_name != user.name and user.email %} &nbsp;·&nbsp; {% endif %}{% if user.email %}{{ user.email }}{% endif %}</div>
      {% endif %}
      <div class="meta">{{ user.phone }} &nbsp;·&nbsp; ID {{ user.id }} &nbsp;·&nbsp; Signed up {{ signed_up }}</div>
      <div class="meta">Profile link: <a href="{{ profile_link }}" target="_blank" rel="noopener">{{ profile_link }}</a></div>
      {% if google_state != 'published' %}
      <div class="meta" id="googleAcct">Google account:
        {% if user.google_email %}<b>{{ user.google_email }}</b>{% else %}<i>unknown</i>{% endif %}
        {% if google_state == 'needs_allowlist' %}
          &nbsp;<span style="color:var(--yellow);font-weight:600">needs allowlisting</span>
          &nbsp;<button onclick="markAllowlisted({{ user.id }})" style="font-size:11px;padding:2px 8px;border-radius:10px;border:1px solid var(--border);background:var(--card);color:var(--text);cursor:pointer">mark allowlisted</button>
        {% elif google_state == 'ok' %}
          &nbsp;<span style="color:var(--green);font-weight:600">allowlisted</span>
        {% else %}
          &nbsp;<input id="googleEmailInput" placeholder="add gmail…" style="font-size:11px;padding:2px 6px;border-radius:6px;border:1px solid var(--border);background:var(--card);color:var(--text)">
          <button onclick="markAllowlisted({{ user.id }}, document.getElementById('googleEmailInput').value)" style="font-size:11px;padding:2px 8px;border-radius:10px;border:1px solid var(--border);background:var(--card);color:var(--text);cursor:pointer">save + allowlisted</button>
        {% endif %}
      </div>
      <script>
      async function markAllowlisted(uid, email){
        const r = await fetch('/admin/user/' + uid + '/google-allowlisted', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({email: email || null})});
        const d = await r.json().catch(() => ({}));
        if (r.ok) location.reload(); else alert(d.message || 'failed');
      }
      </script>
      {% endif %}
    </div>
    <div class="pactions">
      <span class="status-badge">{{ onboarding_label }}</span>
      {% if answered.state %}<span class="status-badge" title="{{ answered.line }}"{% if answered.tone == 'yellow' %} style="background:var(--yellow-soft);color:var(--yellow)"{% endif %}>{{ answered.badge }}</span>{% endif %}
      <button class="btn primary" onclick="showTab('conversation'); setTimeout(() => document.getElementById('msg-body').focus(), 60)">Message</button>
      <button class="btn" onclick="showTab('brain')">Coach brain</button>
      <a class="btn" href="{{ profile_link }}" target="_blank" rel="noopener">Their profile ↗</a>
      {% if not archived %}<button class="btn warn" onclick="archiveUser({{ user.id }}, '{{ user.name|replace("'","\\'") }}')">Archive</button>{% endif %}
    </div>
  </div>
  <div class="tabs">
    <div class="tab active" data-tab="overview" onclick="showTab('overview')">Overview</div>
    <div class="tab" data-tab="conversation" onclick="showTab('conversation')">Conversation</div>
    <div class="tab" data-tab="profile" onclick="showTab('profile')">Profile</div>
    <div class="tab" data-tab="meals" onclick="showTab('meals')">Meals</div>
    <div class="tab" data-tab="logs" onclick="showTab('logs')">Weight & logs</div>
    <div class="tab" data-tab="brain" onclick="showTab('brain')">Coach brain</div>
  </div>
</div>

<div class="content">

  <!-- COACH BRAIN TAB (2026-12-17): the debug view, folded in. Fetched the first time the tab opens
       (/admin/user/<id>/debug?partial=1) so the person page itself stays fast. -->
  <div id="tab-brain" class="tab-pane"><div id="brainBody" class="brain"><p class="muted" style="padding:24px 0">Loading the coach's view…</p></div></div>

  <!-- OVERVIEW TAB -->
  <div id="tab-overview" class="tab-pane active">
    <div class="stats-grid">
      <div class="stat-card">
        <div class="stat-label">Messages Sent</div>
        <div class="stat-value">{{ total_sent }}</div>
        <div class="stat-sub">coach → user</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Messages Received</div>
        <div class="stat-value">{{ total_received }}</div>
        <div class="stat-sub">user → coach</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Response Rate</div>
        <div class="stat-value">{{ response_rate }}%</div>
        <div class="stat-sub">replies / coach msgs</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Meals Logged</div>
        <div class="stat-value">{{ total_meals }}</div>
        <div class="stat-sub">{{ total_calories_logged }} cal · {{ total_protein_logged }}g protein</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Workouts</div>
        <div class="stat-value">{{ workouts_total }}</div>
        <div class="stat-sub">{{ workouts_7d }} in the last 7 days · card, text or said</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">API cost, last 30 days</div>
        <div class="stat-value">${{ '%.2f'|format(cost_30d) }}</div>
        <div class="stat-sub">${{ '%.2f'|format(cost_all) }} all time · measured from every model call for them{% if cost_openai_30d %} · ${{ '%.2f'|format(cost_openai_30d) }} of the 30 days from OpenAI credits{% endif %}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Last Active</div>
        <div class="stat-value" style="font-size:14px">{{ last_active }}</div>
        <div class="stat-sub">{{ days_inactive }}d ago</div>
      </div>
      {% if weight_change is not none %}
      <div class="stat-card">
        <div class="stat-label">Weight Change</div>
        <div class="stat-value" style="color:{% if weight_change < 0 %}var(--green){% elif weight_change > 0 %}var(--yellow){% else %}var(--text){% endif %}">
          {% if weight_change > 0 %}+{% endif %}{{ weight_change }} lbs
        </div>
        <div class="stat-sub">first → latest log</div>
      </div>
      {% endif %}
    </div>

    {% if averages and averages.rows %}
    <div class="table-wrap">
      <div class="table-header"><span>Averages — last {{ averages.days }} days vs the typical user</span>
        <span class="count">typical = median of {{ averages.peers }} active people (setup done, 7+ days in, did something in the window) · <a href="/admin/insights">all insights</a></span></div>
      {% if averages.short %}<div style="padding:10px 16px;font-size:12px;color:var(--yellow)">Under a week of history — these will move a lot.</div>{% endif %}
      <table>
        <tr><th>Metric</th><th>{{ user.name }}</th><th>Typical</th><th></th><th>What it is</th></tr>
        {% for r in averages.rows %}
        <tr>
          <td>{{ r.label }}</td>
          <td style="font-weight:600">{{ r.value }}</td>
          <td style="color:var(--text2)">{{ r.median }}</td>
          <td style="color:{% if r.tone == 'good' %}var(--green){% elif r.tone == 'bad' %}var(--red){% else %}var(--text3){% endif %};white-space:nowrap">
            {% if r.direction == 'up' %}▲ above{% elif r.direction == 'down' %}▼ below{% elif r.direction == 'same' %}≈ typical{% endif %}</td>
          <td style="font-size:12px;color:var(--text3)">{{ r.note }}</td>
        </tr>
        {% endfor %}
      </table>
    </div>
    {% endif %}

    <div class="heatmap-wrap">
      <div class="heatmap-title">30-Day Activity</div>
      <div class="heatmap" id="heatmap"></div>
    </div>
  </div>

  <!-- PROFILE TAB -->
  <div id="tab-profile" class="tab-pane">
    <div class="profile-grid">
      <div class="profile-section">
        <h3>Basic Info</h3>
        {% for label, val in [
          ('Full name', user.full_name), ('Email', user.email),
          ('Age', user.age), ('Gender', user.gender), ('Occupation', user.occupation),
          ('Height', (user.height_ft|string + "'" + (user.height_in|string or '0') + '"') if user.height_ft else None),
          ('Weight', (user.weight_lbs|string + ' lbs') if user.weight_lbs else None),
          ('Body Fat', (user.body_fat_pct|string + '%') if user.body_fat_pct else None),
          ('Wearable', user.wearable)
        ] %}{% if val %}
        <div class="prow"><span class="pl">{{ label }}</span><span class="pv">{{ val }}</span></div>
        {% endif %}{% endfor %}
      </div>
      <div class="profile-section">
        <h3>Goals & Training</h3>
        {% for label, val, confirmed in [
          ('Goal', user.goal, user.confirmed_goal_priority),
          ('Experience', user.experience, None),
          ('Equipment', user.equipment, None),
          ('Training Split', user.confirmed_training_split, user.confirmed_training_split),
          ('Training Days', user.confirmed_training_days, user.confirmed_training_days),
          ('Workout Time', user.confirmed_workout_time, user.confirmed_workout_time),
          ('Workout Days', user.workout_days, None),
          ('Injuries', user.injuries, None),
          ('Activity Level', user.activity_level, None),
        ] %}{% if val %}
        <div class="prow">
          <span class="pl">{{ label }}</span>
          <span class="pv">{{ val }}{% if confirmed %}<span class="confirmed-tag">✓</span>{% endif %}</span>
        </div>
        {% endif %}{% endfor %}
      </div>
      <div class="profile-section">
        <h3>Nutrition Targets</h3>
        {% for label, val, confirmed in [
          ('Calorie Target', (user.calorie_target|string + ' cal') if user.calorie_target else None, user.calorie_target),
          ('Protein Target', (user.protein_target|string + 'g') if user.protein_target else None, user.protein_target),
          ('Diet', user.diet, None),
          ('Restrictions', user.restrictions, None),
          ('Cooking', user.cooking_situation, None),
          ('Food Context', user.food_context, None),
        ] %}{% if val %}
        <div class="prow">
          <span class="pl">{{ label }}</span>
          <span class="pv">{{ val }}{% if confirmed %}<span class="confirmed-tag">✓</span>{% endif %}</span>
        </div>
        {% endif %}{% endfor %}
      </div>
      <div class="profile-section">
        <h3>Lifestyle & Sleep</h3>
        {% for label, val in [
          ('Wake Time', user.wake_time), ('Bedtime', user.sleep_time),
          ('Sleep Quality', user.sleep_quality), ('Stress Level', user.stress_level),
          ('Motivation', user.motivation), ('Obstacle', user.biggest_obstacle),
          ('Existing Tools', user.existing_tools), ('Tools Decision', user.tools_decision),
          ('Weigh-in Day', user.weigh_in_day),
        ] %}{% if val %}
        <div class="prow"><span class="pl">{{ label }}</span><span class="pv">{{ val }}</span></div>
        {% endif %}{% endfor %}
      </div>
    </div>
    {% if coach_memory %}
    <div class="memory-box">
      <h3>Coach Memory</h3>
      <p>{{ coach_memory }}</p>
    </div>
    {% endif %}
    {% if user.delivered_coaching_points %}
    <div class="memory-box">
      <h3>Delivered Coaching Points</h3>
      <p>{{ user.delivered_coaching_points }}</p>
    </div>
    {% endif %}
  </div>

  <!-- CONVERSATION TAB -->
  <div id="tab-conversation" class="tab-pane">
    <div class="convo-wrap">
      <div class="en-bar">
        {% if en_view %}
        <span>In English: {{ en_shown }} text{{ '' if en_shown == 1 else 's' }} translated{% if en_left %}, {{ en_left }} not yet{% endif %}. Tap "original" under a text to see what was sent.</span>
        {% if en_left %}<form method="post" action="/admin/user/{{ user.id }}/translate"><button type="submit">Translate the rest</button></form>{% endif %}
        <a href="/admin/user/{{ user.id }}#conversation">Show as sent</a>
        {% else %}
        <form method="post" action="/admin/user/{{ user.id }}/translate"><button type="submit">Show in English</button></form>
        <span>Translates texts in another language, for reading here only. The coach never sees it.</span>
        {% endif %}
      </div>
      <div class="messages" id="msg-container">
        {% for m in messages %}
        <div class="msg-row {{ m.direction }}">
          <div class="bubble {{ m.direction }}{% if m.failed %} failed{% endif %}">{% if en_view and m.english %}{{ m.english }}<details class="orig"><summary>original</summary>{{ m.body }}</details>{% else %}{{ m.body }}{% endif %}</div>
          <div class="bubble-meta">{% if en_view and m.english %}<span class="tr">translated</span> · {% endif %}{% if m.failed %}<span class="fl">failed{% if m.channel %} ({{ m.channel }}){% endif %}, never reached them</span> · {% endif %}{{ m.time }}{% if m.message_type and m.message_type != '—' %} · {{ m.message_type }}{% endif %}</div>
        </div>
        {% endfor %}
        {% if not messages %}<p style="color:var(--text3);font-size:13px;text-align:center;padding:24px">No messages yet.</p>{% endif %}
      </div>
      <div class="send-wrap">
        <textarea id="msg-body" placeholder="Send a manual message as coach..." rows="2"></textarea>
        <button onclick="sendMsg()">Send</button>
      </div>
      <div class="send-wrap" style="align-items:center;gap:8px;font-size:12px;color:var(--text3)">
        <span>Set their number by hand (the coach goes by it and nothing moves it):</span>
        <input id="hand-cal" type="number" inputmode="numeric" placeholder="{{ user.calorie_target or 'cal' }}" style="width:84px">
        <span>cal</span>
        <input id="hand-pro" type="number" inputmode="numeric" placeholder="{{ user.protein_target or 'g' }}" style="width:64px">
        <span>g protein</span>
        <button onclick="setHandTargets()">Set</button>
        <span id="hand-msg"></span>
      </div>
    </div>
  </div>

  <!-- MEALS TAB -->
  <div id="tab-meals" class="tab-pane">
    <div class="stats-grid" style="grid-template-columns:repeat(3,1fr);margin-bottom:20px">
      <div class="stat-card">
        <div class="stat-label">Total Meals</div>
        <div class="stat-value">{{ total_meals }}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Total Calories</div>
        <div class="stat-value">{{ total_calories_logged }}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Total Protein</div>
        <div class="stat-value">{{ total_protein_logged }}g</div>
      </div>
    </div>
    <div class="table-wrap">
      <div class="table-header">
        <span>Logged Meals</span>
        <span class="count">{{ total_meals }} entries</span>
      </div>
      <table>
        <thead><tr>
          <th>Time</th><th>Description</th><th>Cal</th><th>Protein</th><th>Carbs</th><th>Fat</th><th>Source</th><th>Confidence</th>
        </tr></thead>
        <tbody>
        {% for m in meals %}
        <tr>
          <td style="white-space:nowrap;color:var(--text3)">{{ m.eaten_at }}</td>
          <td>{{ m.description }}</td>
          <td>{{ m.calories }}</td>
          <td>{{ m.protein_g }}g</td>
          <td>{{ m.carbs_g }}g</td>
          <td>{{ m.fat_g }}g</td>
          <td><span class="badge {{ m.source }}">{{ m.source }}</span></td>
          <td><span class="badge {{ m.confidence }}">{{ m.confidence }}</span></td>
        </tr>
        {% endfor %}
        {% if not meals %}<tr><td colspan="8" style="text-align:center;color:var(--text3);padding:24px">No meals logged yet.</td></tr>{% endif %}
        </tbody>
      </table>
    </div>
  </div>

  <!-- WEIGHT & LOGS TAB -->
  <div id="tab-logs" class="tab-pane">
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px">
      <div>
        <div class="table-wrap">
          <div class="table-header">
            <span>Weight Log</span>
            <span class="count">{{ weight_logs|length }} entries</span>
          </div>
          <table>
            <thead><tr><th>Date</th><th>Weight</th><th>Notes</th></tr></thead>
            <tbody>
            {% for w in weight_logs %}
            <tr>
              <td style="color:var(--text3);white-space:nowrap">{{ w.weighed_at }}</td>
              <td style="font-weight:600">{{ w.weight_lbs }} lbs</td>
              <td style="color:var(--text3)">{{ w.notes }}</td>
            </tr>
            {% endfor %}
            {% if not weight_logs %}<tr><td colspan="3" style="text-align:center;color:var(--text3);padding:20px">No weight logs yet.</td></tr>{% endif %}
            </tbody>
          </table>
        </div>
      </div>
      <div>
        <div class="table-wrap">
          <div class="table-header">
            <span>Daily Logs</span>
            <span class="count">Last 30 days</span>
          </div>
          <table>
            <thead><tr><th>Date</th><th>Sleep</th><th>Energy</th><th>Rating</th><th>Trained</th></tr></thead>
            <tbody>
            {% for dl in daily_logs %}
            <tr>
              <td style="color:var(--text3);white-space:nowrap">{{ dl.date }}</td>
              <td>{% if dl.sleep_hours != '—' %}{{ dl.sleep_hours }}h{% else %}—{% endif %}</td>
              <td>{% if dl.energy_level != '—' %}{{ dl.energy_level }}/5{% else %}—{% endif %}</td>
              <td>{% if dl.daily_rating != '—' %}{{ dl.daily_rating }}/5{% else %}—{% endif %}</td>
              <td>{% if dl.workout_confirmed %}<span style="color:var(--green)">✓</span>{% else %}—{% endif %}</td>
            </tr>
            {% endfor %}
            {% if not daily_logs %}<tr><td colspan="5" style="text-align:center;color:var(--text3);padding:20px">No daily logs yet.</td></tr>{% endif %}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>

</div><!-- /content -->

<script>
const userId = {{ user.id }};
const activityDays = {{ activity_days | tojson }};

function showTab(name) {
  if (!document.getElementById('tab-' + name)) return;
  document.querySelectorAll('.tab-pane').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  document.getElementById('tab-' + name).classList.add('active');
  const tabEl = document.querySelector('.tab[data-tab="' + name + '"]');
  if (tabEl) tabEl.classList.add('active');
  if (location.hash !== '#' + name) history.replaceState(null, '', '#' + name);
  if (name === 'brain') loadBrain();
  if (name === 'conversation') {
    setTimeout(() => {
      const c = document.getElementById('msg-container');
      if (c) c.scrollTop = c.scrollHeight;
    }, 50);
  }
}

async function sendMsg() {
  const body = document.getElementById('msg-body').value.trim();
  if (!body) return;
  if (window._sendInFlight) return;   // double-click / double-handler guard
  window._sendInFlight = true;
  try {
    await fetch('/admin/send', {
      method: 'POST',
      headers: {'Content-Type': 'application/x-www-form-urlencoded'},
      body: 'user_id=' + userId + '&body=' + encodeURIComponent(body)
    });
    document.getElementById('msg-body').value = '';
    location.reload();
  } finally {
    window._sendInFlight = false;
  }
}

async function setHandTargets() {
  const cal = document.getElementById('hand-cal').value.trim();
  const pro = document.getElementById('hand-pro').value.trim();
  const msg = document.getElementById('hand-msg');
  if (!cal && !pro) return;
  if (!confirm('Set ' + [cal && cal + ' cal', pro && pro + 'g protein'].filter(Boolean).join(' and ') + ' a day for this person?')) return;
  const res = await fetch('/admin/targets/set', {
    method: 'POST',
    headers: {'Content-Type': 'application/x-www-form-urlencoded'},
    body: 'user_id=' + userId + '&calories=' + encodeURIComponent(cal) + '&protein=' + encodeURIComponent(pro)
  });
  const out = await res.json();
  if (out.status === 'ok') { location.reload(); } else { msg.textContent = out.message || 'Not set.'; }
}

// Build heatmap
(function() {
  const hm = document.getElementById('heatmap');
  if (!hm) return;
  const max = Math.max(...activityDays.map(d => d.count), 1);
  activityDays.forEach(d => {
    const bar = document.createElement('div');
    bar.className = 'heatmap-bar';
    const pct = d.count / max;
    const h = Math.max(4, Math.round(pct * 48));
    bar.style.height = h + 'px';
    bar.style.background = d.count === 0 ? 'var(--border)' : `color-mix(in srgb, var(--accent) ${Math.round(25 + pct * 75)}%, transparent)`;
    bar.title = d.date + ': ' + d.count + ' msg' + (d.count !== 1 ? 's' : '');
    hm.appendChild(bar);
  });
})();

// Scroll conversation to bottom on load if that tab is active
const msgC = document.getElementById('msg-container');
if (msgC) msgC.scrollTop = msgC.scrollHeight;

let _brainLoaded = false;
async function loadBrain(){
  if (_brainLoaded) return;
  _brainLoaded = true;
  const box = document.getElementById('brainBody');
  try {
    const r = await fetch('/admin/user/{{ user.id }}/debug?partial=1');
    if (!r.ok) throw new Error('HTTP ' + r.status);
    box.innerHTML = await r.text();
    // scripts set through innerHTML don't run; re-create them so the job / edit buttons work
    box.querySelectorAll('script').forEach(old => { const s = document.createElement('script'); s.textContent = old.textContent; old.replaceWith(s); });
  } catch (e) {
    _brainLoaded = false;
    box.innerHTML = '<p class="muted" style="padding:24px 0">Could not load the coach view (' + e.message + '). Open the tab again to retry.</p>';
  }
}

// the tab is in the URL (#conversation, #brain): links from Home and the old /debug URL land on it.
// Runs after loadBrain's state is declared (a `let` read before its line throws).
if (location.hash) showTab(location.hash.slice(1));

async function archiveUser(uid, name){
  if (!confirm('Archive ' + name + ' (id ' + uid + ')?\\n\\nEvery row is kept under this id and the number is released, so their next sign-up starts fresh. Nothing is sent. Restore any time.')) return;
  const r = await fetch('/admin/user/' + uid + '/archive', {method:'POST'});
  const d = await r.json().catch(() => ({}));
  if (r.ok) location.reload(); else alert(d.message || 'Archive failed.');
}
</script>
</div></div>{{ shell_js }}
</body>
</html>
"""


# ─── Health Check ───────────────────────────────────
@app.route("/")
def health():
    return jsonify({"status": "ok", "app": "cued", "version": "0.1.0"})


# ─── HTML Templates ─────────────────────────────────

# ─── App Startup ────────────────────────────────────
def _install_shutdown_drain():
    """SIGTERM (a deploy swapping the container) → flush the in-memory inbound buffers
    before exiting, so a turn that was 20s from its timer isn't lost. Whatever can't finish
    in the grace period is still marked in inbound_pending for the next boot."""
    if not config.INBOUND_DRAIN_ON_SIGTERM_ENABLED:
        return
    import signal

    def _on_term(signum, frame):
        try:
            from message_buffer import drain_all
            n = drain_all("sigterm")
            logger.warning("SHUTDOWN_DRAIN signal=%s flushed=%d", signum, n)
        except Exception as e:  # noqa: BLE001
            logger.error("SHUTDOWN_DRAIN_FAILED err=%s", e, exc_info=True)
        os._exit(0)
    signal.signal(signal.SIGTERM, _on_term)


def _recover_inbound_in_background():
    """Boot: replay the turns the previous process never finished (inbound_recovery)."""
    if not config.INBOUND_RECOVERY_ENABLED:
        return
    import threading

    def _run():
        # A marker younger than INBOUND_RECOVERY_MIN_AGE_S at boot is exactly the drained-
        # then-killed turn (live 2026-10-09 20:30 PT: "What do you think" was 3s old when the
        # new process looked) — it can't be told from a turn this process is about to own, so
        # come back once it has aged instead of leaving it forever.
        import time as _time
        try:
            from inbound_recovery import recover_orphans
            for _attempt in range(3):
                out = recover_orphans(process_buffered_message)
                if not out.get("fresh"):
                    break
                _time.sleep(config.INBOUND_RECOVERY_MIN_AGE_S + 15)
        except Exception as e:  # noqa: BLE001
            logger.error("INBOUND_RECOVERY_FAILED err=%s", e, exc_info=True)
    threading.Thread(target=_run, name="inbound-recovery", daemon=True).start()


if __name__ == "__main__":
    logger.info("Starting Cued...")
    _install_shutdown_drain()
    start_scheduler()
    _recover_inbound_in_background()
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=False)
