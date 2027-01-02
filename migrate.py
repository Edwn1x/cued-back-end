"""
One-time migration script — adds columns that were added to models.py
after the initial database was created.

Run once on the production database:
    python migrate.py

Safe to run multiple times — each ALTER TABLE is wrapped in a try/except
that ignores "column already exists" errors.
"""

import logging
import time
from sqlalchemy import text
from models import engine

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("migrate")

MIGRATIONS = [
    # Added: per-user timezone
    "ALTER TABLE users ADD COLUMN user_timezone VARCHAR(50) DEFAULT 'America/Los_Angeles'",
    # Added: onboarding state tracking
    "ALTER TABLE users ADD COLUMN onboarding_step INTEGER DEFAULT 0",
    # Added: pending clarification tracking
    "ALTER TABLE users ADD COLUMN pending_clarification_topic VARCHAR(50)",
    "ALTER TABLE users ADD COLUMN pending_clarification_answer TEXT",
    # Added: macro targets
    "ALTER TABLE users ADD COLUMN calorie_target INTEGER",
    "ALTER TABLE users ADD COLUMN protein_target INTEGER",
    "ALTER TABLE users ADD COLUMN targets_explained BOOLEAN DEFAULT FALSE",
    # Added: food context and tone
    "ALTER TABLE users ADD COLUMN food_context TEXT",
    "ALTER TABLE users ADD COLUMN communication_style TEXT",
    # Added: engagement tracking
    "ALTER TABLE users ADD COLUMN unanswered_count INTEGER DEFAULT 0",
    # Added: memory fields
    "ALTER TABLE users ADD COLUMN memory TEXT",
    "ALTER TABLE users ADD COLUMN coaching_summary TEXT",
    # Added: goodnight quiet mode
    "ALTER TABLE users ADD COLUMN quiet_until TIMESTAMP",
    # Added: daily totals cache on users
    "ALTER TABLE users ADD COLUMN calories_today INTEGER DEFAULT 0",
    "ALTER TABLE users ADD COLUMN protein_today INTEGER DEFAULT 0",
    "ALTER TABLE users ADD COLUMN carbs_today INTEGER DEFAULT 0",
    "ALTER TABLE users ADD COLUMN fat_today INTEGER DEFAULT 0",
    "ALTER TABLE users ADD COLUMN totals_date VARCHAR(10)",
    # Added: confirmed decisions
    "ALTER TABLE users ADD COLUMN confirmed_goal_priority VARCHAR(50)",
    "ALTER TABLE users ADD COLUMN confirmed_training_split VARCHAR(50)",
    "ALTER TABLE users ADD COLUMN confirmed_workout_time VARCHAR(10)",
    "ALTER TABLE users ADD COLUMN confirmed_training_days VARCHAR(100)",
    # Added: workout_confirmed on daily_logs
    "ALTER TABLE daily_logs ADD COLUMN workout_confirmed BOOLEAN DEFAULT FALSE",
    # Added: weigh-in scheduling + tools tracking + photo meal pending state
    "ALTER TABLE users ADD COLUMN weigh_in_day VARCHAR(10)",
    "ALTER TABLE users ADD COLUMN existing_tools TEXT",
    "ALTER TABLE users ADD COLUMN tools_decision VARCHAR(20)",
    "ALTER TABLE users ADD COLUMN pending_photo_meal TEXT",
    "ALTER TABLE users ADD COLUMN active_meal_id INTEGER",
    "ALTER TABLE users ADD COLUMN active_meal_updated_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN avg_steps INTEGER",
    "ALTER TABLE users ADD COLUMN current_split VARCHAR(50)",
    # Added: variable wake time support
    "ALTER TABLE users ADD COLUMN wake_time_alt VARCHAR(10)",
    "ALTER TABLE users ADD COLUMN wake_days_alt VARCHAR(50)",
    # Added: weight_logs table (CREATE TABLE IF NOT EXISTS)
    """CREATE TABLE IF NOT EXISTS weight_logs (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id),
        weighed_at TIMESTAMP DEFAULT NOW(),
        weight_lbs FLOAT NOT NULL,
        notes TEXT
    )""",
    # Added: Berkeley-specific profile fields
    "ALTER TABLE users ADD COLUMN which_gym VARCHAR(50)",
    "ALTER TABLE users ADD COLUMN meal_plan_status VARCHAR(20)",
    "ALTER TABLE users ADD COLUMN year VARCHAR(20)",
    # Added: onboarding A/B tracking
    "ALTER TABLE users ADD COLUMN onboarding_hook_template VARCHAR(50)",
    "ALTER TABLE users ADD COLUMN first_reply_at TIMESTAMP",
    # Added: feature state tracking
    "ALTER TABLE users ADD COLUMN features_introduced JSON",
    "ALTER TABLE users ADD COLUMN coaching_branch VARCHAR(30)",
    "ALTER TABLE users ADD COLUMN seen_exercise_demos JSON",
    # Added: dining hall menu cache table
    """CREATE TABLE IF NOT EXISTS dining_menu_items (
        id SERIAL PRIMARY KEY,
        scraped_date VARCHAR(10) NOT NULL,
        hall VARCHAR(50) NOT NULL,
        meal_period VARCHAR(20) NOT NULL,
        station VARCHAR(100),
        item_name VARCHAR(200) NOT NULL,
        calories INTEGER,
        protein_g FLOAT,
        carbs_g FLOAT,
        fat_g FLOAT,
        fiber_g FLOAT,
        serving_size VARCHAR(50),
        allergens TEXT,
        dietary_tags TEXT,
        created_at TIMESTAMP DEFAULT NOW()
    )""",
    "CREATE INDEX IF NOT EXISTS idx_dining_date_hall ON dining_menu_items (scraped_date, hall)",
    "ALTER TABLE users ADD COLUMN session_state JSON",
    # Phase A memory architecture: categorized profile JSON, coaching-point repetition guard, summary watermark
    "ALTER TABLE users ADD COLUMN user_profile_memory JSON",
    "ALTER TABLE users ADD COLUMN delivered_coaching_points TEXT",
    "ALTER TABLE users ADD COLUMN last_compressed_message_id INTEGER",
    # Phase C1.5: token_usage table for measured cost tracking
    """CREATE TABLE IF NOT EXISTS token_usage (
        id SERIAL PRIMARY KEY,
        user_id INTEGER REFERENCES users(id),
        created_at TIMESTAMP DEFAULT NOW(),
        model VARCHAR(10),
        site VARCHAR(60),
        input_tokens INTEGER DEFAULT 0,
        cache_creation_input_tokens INTEGER DEFAULT 0,
        cache_read_input_tokens INTEGER DEFAULT 0,
        output_tokens INTEGER DEFAULT 0,
        cost_usd FLOAT DEFAULT 0
    )""",
    "CREATE INDEX IF NOT EXISTS idx_token_usage_created_at ON token_usage (created_at)",
    "CREATE INDEX IF NOT EXISTS idx_token_usage_user_created ON token_usage (user_id, created_at)",
    # Fix C1.5 FK gap: original token_usage.user_id FK had no ON DELETE clause,
    # which defaults to NO ACTION on Postgres — meaning admin user-delete fails
    # with ForeignKeyViolation if any token_usage rows reference that user.
    # Switch to ON DELETE SET NULL so cost rows survive (real spend, keep them)
    # but stop referencing the deleted user. Idempotent via DROP IF EXISTS.
    "ALTER TABLE token_usage DROP CONSTRAINT IF EXISTS token_usage_user_id_fkey",
    "ALTER TABLE token_usage ADD CONSTRAINT token_usage_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL",
    # Waitlist endpoint — new live site (cued.fit) signs users up here before
    # admin activates. See plans/cued-memory-architecture-joyful-ullman.md.
    "ALTER TABLE users ADD COLUMN email VARCHAR(200)",
    "ALTER TABLE users ADD COLUMN signup_source VARCHAR(40)",
    "ALTER TABLE users ADD COLUMN waitlist_status VARCHAR(20)",
    "ALTER TABLE users ADD COLUMN activated_at TIMESTAMP",
    # Partial index for the admin Waitlist tab — keeps the query fast even
    # as the waitlist grows. Postgres-only syntax (SQLite ignores WHERE
    # clause silently; that's fine for dev).
    "CREATE INDEX IF NOT EXISTS idx_users_waitlist_pending ON users (waitlist_status) WHERE waitlist_status = 'pending'",
    # Phase 1: webhook idempotency ledger — dedup Twilio MessageSid retries so a
    # slow-webhook re-delivery can't double-write state. UNIQUE(message_sid) is
    # the whole mechanism. ON DELETE SET NULL so user-delete never blocks on it.
    """CREATE TABLE IF NOT EXISTS processed_messages (
        id SERIAL PRIMARY KEY,
        message_sid VARCHAR(64) UNIQUE NOT NULL,
        user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        received_at TIMESTAMP DEFAULT NOW()
    )""",
    # Phase 1: append-only episodic Event table (went_to_gym, in_class, ...),
    # written synchronously by the deterministic inbound detector; read by the
    # scheduler gates windowed to the user's LOCAL day.
    """CREATE TABLE IF NOT EXISTS events (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        event_type VARCHAR(30) NOT NULL,
        occurred_at TIMESTAMP DEFAULT NOW(),
        ends_at TIMESTAMP,
        source VARCHAR(20) DEFAULT 'regex',
        raw_text TEXT,
        created_at TIMESTAMP DEFAULT NOW()
    )""",
    "CREATE INDEX IF NOT EXISTS idx_events_user_occurred ON events (user_id, occurred_at)",
    # Phase 1: split pointer (last completed split day + when + provenance).
    "ALTER TABLE users ADD COLUMN split_pointer_day VARCHAR(30)",
    "ALTER TABLE users ADD COLUMN split_pointer_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN split_pointer_source VARCHAR(10)",
    # Phase 3: soft-delete for manage_log (filter via models.active()).
    "ALTER TABLE meals ADD COLUMN deleted_at TIMESTAMP",
    "ALTER TABLE workouts ADD COLUMN deleted_at TIMESTAMP",
    "ALTER TABLE events ADD COLUMN deleted_at TIMESTAMP",
    # Phase 4: heartbeat tick decision log (anti-repetition signal).
    """CREATE TABLE IF NOT EXISTS heartbeat_ticks (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        decided_at TIMESTAMP DEFAULT NOW(),
        spoke BOOLEAN DEFAULT FALSE,
        reason TEXT,
        message TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS idx_heartbeat_user_decided ON heartbeat_ticks (user_id, decided_at)",
    # Phase 5: nightly consolidation audit/rollback + episodic digest.
    "ALTER TABLE users ADD COLUMN last_episodic_message_id INTEGER",
    """CREATE TABLE IF NOT EXISTS consolidation_runs (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        ran_at TIMESTAMP DEFAULT NOW(),
        valid_before INTEGER DEFAULT 0,
        removed_count INTEGER DEFAULT 0,
        aborted BOOLEAN DEFAULT FALSE,
        summary TEXT,
        diff JSONB,
        prev_profile JSONB
    )""",
    "CREATE INDEX IF NOT EXISTS idx_consolidation_user_ran ON consolidation_runs (user_id, ran_at)",
    """CREATE TABLE IF NOT EXISTS episodic_digests (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        occurred_on TIMESTAMP DEFAULT NOW(),
        text TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT NOW(),
        deleted_at TIMESTAMP
    )""",
    "CREATE INDEX IF NOT EXISTS idx_episodic_user_occurred ON episodic_digests (user_id, occurred_on)",
    # Burn-in: append-only edit audit for manage_log edits (meals/workouts/events).
    "ALTER TABLE meals ADD COLUMN edits JSONB",
    "ALTER TABLE workouts ADD COLUMN edits JSONB",
    "ALTER TABLE events ADD COLUMN edits JSONB",
    # Addendum: heartbeat search-budget instrumentation (decision, not just outcome).
    "ALTER TABLE heartbeat_ticks ADD COLUMN search_available BOOLEAN DEFAULT FALSE",
    "ALTER TABLE heartbeat_ticks ADD COLUMN search_used BOOLEAN DEFAULT FALSE",
    "ALTER TABLE heartbeat_ticks ADD COLUMN search_query TEXT",
    # users.activity_level is a free-text phrase from the onboarding extractor; prod
    # was widened to VARCHAR(500) by hand, models.py now declares 500 — this makes
    # any DB created before that match. Widening is idempotent + non-destructive.
    "ALTER TABLE users ALTER COLUMN activity_level TYPE VARCHAR(500)",
    # Same drift, found live 2026-09-11 (user 27's workout_time was a 44-char phrase that
    # prod accepted and the model would not): align every free-text-ish onboarding column
    # to prod's actual width. Widening only — idempotent, non-destructive.
    "ALTER TABLE users ALTER COLUMN workout_time TYPE VARCHAR(50)",
    "ALTER TABLE users ALTER COLUMN confirmed_workout_time TYPE VARCHAR(500)",
    "ALTER TABLE users ALTER COLUMN confirmed_training_split TYPE VARCHAR(500)",
    "ALTER TABLE users ALTER COLUMN wake_time TYPE VARCHAR(500)",
    "ALTER TABLE users ALTER COLUMN sleep_time TYPE VARCHAR(500)",
    "ALTER TABLE users ALTER COLUMN cooking_situation TYPE VARCHAR(500)",
    # Photon migration Phase 2: channel routing + delivery outcome. DEFAULTs backfill
    # every existing row as sms/sent so the keystone (increment_unanswered) never sees
    # an ambiguous NULL on legacy rows. Index name matches SQLAlchemy's index=True
    # convention so create_all and migrate agree on a fresh DB.
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS channel VARCHAR(10) DEFAULT 'sms'",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS provider_sid VARCHAR(80)",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS delivery_status VARCHAR(12) DEFAULT 'sent'",
    "CREATE INDEX IF NOT EXISTS ix_messages_provider_sid ON messages (provider_sid)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS preferred_channel VARCHAR(10) DEFAULT 'sms'",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS channel_failed_over BOOLEAN DEFAULT FALSE",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS channel_failover_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS photon_user_id VARCHAR(64)",
    # Bounded target override (2026-09-14): the user's pick vs the computed pair.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS calorie_target_computed INTEGER",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS protein_target_computed INTEGER",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS targets_source VARCHAR(16)",
    # Adaptive targets (2026-09-14): weigh-in opt-out + the per-cycle audit table.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS weigh_in_opt_out BOOLEAN DEFAULT FALSE",
    # Per-user nutrition-day rollover hour (local). 0 = midnight default; shifted only
    # when a user explicitly asks (set_day_reset). timefmt.local_day_bounds reads it.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS day_reset_hour INTEGER DEFAULT 0",
    # Per-user saved menus (save_menu tool → saved_menus.py). Reference material a user
    # sends to log from later; TTL-aged in context, not evicted from storage.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS saved_menus JSON",
    # Cross-turn image persistence (recent_media.py). A short record of recent inbound
    # photos + what the coach read off them, so later turns don't lose / re-ask them.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS recent_photos JSON",
    # Workout card web-link fallback (set_card_delivery / workouts/card.py).
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS prefers_card_link BOOLEAN DEFAULT FALSE",
    # Weather location override (weather.py / set_weather_location). Null → Berkeley default
    # (config.WEATHER_DEFAULT_*). Powers the morning-brief weather line + get_weather answer.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS weather_lat DOUBLE PRECISION",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS weather_lng DOUBLE PRECISION",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS weather_place VARCHAR(120)",
    # STOP opt-out (iMessage): unsubscribed state + pending-confirmation flag. See optout.py.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS opted_out BOOLEAN DEFAULT FALSE",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS pending_optout_confirm BOOLEAN DEFAULT FALSE",
    """CREATE TABLE IF NOT EXISTS target_adjustments (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id),
        at TIMESTAMP DEFAULT NOW(),
        old_target INTEGER,
        new_target INTEGER,
        changed BOOLEAN DEFAULT FALSE,
        reason VARCHAR(300),
        est_expenditure INTEGER,
        trend_delta_lbs DOUBLE PRECISION,
        counted_days INTEGER,
        weighins INTEGER
    )""",
    "CREATE INDEX IF NOT EXISTS idx_target_adjustments_user_at ON target_adjustments (user_id, at)",
    # Workout logger (iMessage card), Phase 1: sessions + set rows beside the legacy workouts table.
    """CREATE TABLE IF NOT EXISTS workout_sessions (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id),
        date TIMESTAMP DEFAULT NOW(),
        template_key VARCHAR(30),
        status VARCHAR(12) DEFAULT 'planned',
        started_at TIMESTAMP,
        finished_at TIMESTAMP,
        card_session JSON,
        card_message_id VARCHAR(120),
        total_volume_lb INTEGER,
        pr_count INTEGER
    )""",
    "CREATE INDEX IF NOT EXISTS idx_workout_sessions_user_date ON workout_sessions (user_id, date)",
    # 2026-10-14: how a session closed, so the coach can explain "why did my workout stop".
    "ALTER TABLE workout_sessions ADD COLUMN closed_via VARCHAR(12)",
    """CREATE TABLE IF NOT EXISTS set_logs (
        id SERIAL PRIMARY KEY,
        session_id INTEGER NOT NULL REFERENCES workout_sessions(id),
        exercise VARCHAR(40) NOT NULL,
        exercise_label VARCHAR(60),
        set_index INTEGER DEFAULT 0,
        planned_weight DOUBLE PRECISION,
        planned_reps INTEGER,
        actual_weight DOUBLE PRECISION,
        actual_reps INTEGER,
        done BOOLEAN DEFAULT FALSE,
        done_at TIMESTAMP,
        source VARCHAR(10),
        provider_message_ref VARCHAR(120)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_set_logs_session ON set_logs (session_id)",
    "CREATE INDEX IF NOT EXISTS idx_set_logs_exercise ON set_logs (exercise)",
    # 2026-12-27, the flexible card: what a set of the row is, and the numbers the new kinds carry. All empty on
    # existing rows, which read as before (workouts/kinds.py).
    "ALTER TABLE set_logs ADD COLUMN kind VARCHAR(8)",
    "ALTER TABLE set_logs ADD COLUMN detail VARCHAR(40)",
    "ALTER TABLE set_logs ADD COLUMN planned_seconds INTEGER",
    "ALTER TABLE set_logs ADD COLUMN actual_seconds INTEGER",
    "ALTER TABLE set_logs ADD COLUMN planned_distance_m DOUBLE PRECISION",
    "ALTER TABLE set_logs ADD COLUMN actual_distance_m DOUBLE PRECISION",
    # 2026-12-28: a name the coach gives a card, and the rest it plans between sets of an exercise. Both empty on
    # every existing row: a session is called by its day and no rest is counted, as before.
    "ALTER TABLE workout_sessions ADD COLUMN title VARCHAR(30)",
    "ALTER TABLE workout_sessions ADD COLUMN place VARCHAR(60)",
    "ALTER TABLE set_logs ADD COLUMN rest_seconds INTEGER",
    # 2026-12-28: a warm-up set. Empty on every existing row: a working set, as before.
    "ALTER TABLE set_logs ADD COLUMN warmup BOOLEAN",
    # RSF line / location / receipts series (2026-09-14), §1.1: shared tables.
    """CREATE TABLE IF NOT EXISTS signals (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id),
        kind VARCHAR(20) NOT NULL,
        ts TIMESTAMP DEFAULT NOW(),
        source VARCHAR(30),
        payload JSON,
        expires_at TIMESTAMP
    )""",
    "CREATE INDEX IF NOT EXISTS idx_signals_user_kind_ts ON signals (user_id, kind, ts)",
    """CREATE TABLE IF NOT EXISTS pantry (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id),
        item VARCHAR(80) NOT NULL,
        label VARCHAR(80),
        qty DOUBLE PRECISION,
        unit VARCHAR(20),
        est_grams DOUBLE PRECISION,
        protein_per_100g DOUBLE PRECISION,
        added_at TIMESTAMP DEFAULT NOW(),
        source VARCHAR(10),
        depleted_at TIMESTAMP
    )""",
    "CREATE INDEX IF NOT EXISTS idx_pantry_user ON pantry (user_id, depleted_at)",
    # inbound_pending: a row per buffered inbound turn, so a deploy can't silently drop one.
    """CREATE TABLE IF NOT EXISTS inbound_pending (
        phone VARCHAR(20) PRIMARY KEY,
        user_id INTEGER NOT NULL,
        first_message_id INTEGER,
        has_image BOOLEAN DEFAULT FALSE,
        created_at TIMESTAMP,
        updated_at TIMESTAMP
    )""",
    # stock_pantry (photo of a package not eaten yet): the estimate rides the row so the
    # later "ate the whole thing" logs from it.
    "ALTER TABLE pantry ADD COLUMN kcal_per_100g DOUBLE PRECISION",
    """CREATE TABLE IF NOT EXISTS gym_occupancy (
        id SERIAL PRIMARY KEY,
        facility VARCHAR(20) NOT NULL,
        ts TIMESTAMP DEFAULT NOW(),
        pct INTEGER,
        est_wait_min INTEGER,
        raw JSON
    )""",
    "CREATE INDEX IF NOT EXISTS idx_gym_occupancy_facility_ts ON gym_occupancy (facility, ts)",
    """CREATE TABLE IF NOT EXISTS places (
        id SERIAL PRIMARY KEY,
        slug VARCHAR(40) NOT NULL,
        name VARCHAR(80),
        lat DOUBLE PRECISION,
        lng DOUBLE PRECISION,
        radius_m INTEGER DEFAULT 120,
        walk_min_to_rsf INTEGER,
        user_id INTEGER REFERENCES users(id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_places_slug ON places (slug)",
    # §2.6/§2.7/§3.5
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS queue_opt_in BOOLEAN DEFAULT FALSE",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS location_opt_out BOOLEAN DEFAULT FALSE",
    """CREATE TABLE IF NOT EXISTS queue_tickets (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id),
        ticket_id VARCHAR(80) NOT NULL,
        joined_at TIMESTAMP DEFAULT NOW(),
        est_wait_min INTEGER,
        summoned_at TIMESTAMP,
        left_at TIMESTAMP,
        status VARCHAR(12) DEFAULT 'open'
    )""",
    "CREATE INDEX IF NOT EXISTS idx_queue_tickets_user_status ON queue_tickets (user_id, status)",
    # Photon migration Phase 4B: unknown-sender ledger (Business-tier trigger count).
    """CREATE TABLE IF NOT EXISTS unknown_inbounds (
        id SERIAL PRIMARY KEY,
        handle VARCHAR(200) NOT NULL,
        channel VARCHAR(10) DEFAULT 'imessage',
        body_preview VARCHAR(200),
        received_at TIMESTAMP DEFAULT NOW()
    )""",
    "CREATE INDEX IF NOT EXISTS idx_unknown_inbounds_received ON unknown_inbounds (received_at)",
    # Waitlist with a profile + iMessage opt-in up front (2026-09-19): first inbound
    # iMessage stamps the line as open; activation reads it (INVESTIGATION.md §2.3).
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS imessage_opted_in_at TIMESTAMP",
    # 2026-09-20: the sign-up chat collects the full name for us; `name` stays first-only.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS full_name VARCHAR(200)",
    # Per-user routine override for the workout card (user 42's pasted PPL, 2026-09-22)
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS custom_templates JSON",
    # Exercise demos already shown to this user (exercise_demos.py): {canonical_key: true}.
    # Gates the one-time per-movement form link so it never repeats.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS seen_exercise_demos JSON",
    # The user's own split days, in order (user 43's stated bro split, 2026-09-22)
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS split_days JSON",
    # Stated lifts for first-card calibration (user 33's bench-135-did-35 card, 2026-09-23)
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS lift_anchors JSON",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS reported_maintenance INTEGER",
    # What they eat NOW (2026-10-27, user 77 ate ~2000, was handed 3100): the first target ramps from it
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS reported_intake INTEGER",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS reported_protein_intake INTEGER",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS food_logger VARCHAR(30)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS food_logger_status VARCHAR(12)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS food_logger_since TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS parity_suggested_at TIMESTAMP",
    # Reminders: explicit "remind me" promises fired by code at the named local time (2026-09-22)
    """CREATE TABLE IF NOT EXISTS reminders (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        text VARCHAR(300) NOT NULL,
        local_time VARCHAR(5) NOT NULL,
        recur_days VARCHAR(30),
        fire_at TIMESTAMP NOT NULL,
        source VARCHAR(20) DEFAULT 'model',
        active BOOLEAN DEFAULT TRUE,
        created_at TIMESTAMP DEFAULT NOW(),
        last_sent_at TIMESTAMP,
        sent_count INTEGER DEFAULT 0,
        cancelled_at TIMESTAMP
    )""",
    "CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders (active, fire_at)",
    # Deferred tasks: "i'll find out and text you" kept by code on a 60s sweep (agent_tasks.py, 2026-10-05)
    """CREATE TABLE IF NOT EXISTS agent_tasks (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        goal VARCHAR(300) NOT NULL,
        kind VARCHAR(10) DEFAULT 'lookup',
        run_at TIMESTAMP NOT NULL,
        every_minutes INTEGER,
        until TIMESTAMP,
        status VARCHAR(12) DEFAULT 'pending',
        source VARCHAR(20) DEFAULT 'model',
        runs INTEGER DEFAULT 0,
        last_run_at TIMESTAMP,
        finished_at TIMESTAMP,
        result TEXT,
        watch_last TEXT,
        created_at TIMESTAMP DEFAULT NOW()
    )""",
    "CREATE INDEX IF NOT EXISTS idx_agent_tasks_due ON agent_tasks (status, run_at)",
    # The commitments ledger (commitments.py, 2026-12-05): what they said they'd do / what the coach said it'd come back to
    """CREATE TABLE IF NOT EXISTS handoffs (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        token VARCHAR(40) NOT NULL UNIQUE,
        kind VARCHAR(8) NOT NULL,
        title VARCHAR(160) NOT NULL,
        payload JSON,
        created_at TIMESTAMP DEFAULT NOW(),
        opened_at TIMESTAMP,
        opens INTEGER DEFAULT 0
    )""",
    "CREATE INDEX IF NOT EXISTS ix_handoffs_user_id ON handoffs (user_id)",
    """CREATE TABLE IF NOT EXISTS commitments (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        who VARCHAR(8) NOT NULL,
        what VARCHAR(200) NOT NULL,
        due_at TIMESTAMP,
        next_check_at TIMESTAMP,
        status VARCHAR(10) DEFAULT 'open',
        outcome VARCHAR(300),
        source VARCHAR(20) DEFAULT 'model',
        follow_ups INTEGER DEFAULT 0,
        attempts INTEGER DEFAULT 0,
        light BOOLEAN DEFAULT FALSE,
        last_follow_up_at TIMESTAMP,
        opened_at TIMESTAMP DEFAULT NOW(),
        closed_at TIMESTAMP
    )""",
    "CREATE INDEX IF NOT EXISTS idx_commitments_user ON commitments (user_id)",
    "CREATE INDEX IF NOT EXISTS idx_commitments_due ON commitments (status, next_check_at)",
    # Sources on file + routines (sources.py / agent_tasks routine kind, 2026-11-02): where
    # their stuff is posted, and the recurring check that proposes (never commits) from it.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS sources JSON",
    "ALTER TABLE agent_tasks ADD COLUMN IF NOT EXISTS source_url VARCHAR(300)",
    "ALTER TABLE agent_tasks ADD COLUMN IF NOT EXISTS at_local VARCHAR(5)",
    "ALTER TABLE agent_tasks ADD COLUMN IF NOT EXISTS weekday INTEGER",
    "ALTER TABLE agent_tasks ADD COLUMN IF NOT EXISTS cycle_at TIMESTAMP",
    # The coach's own computer (computer.py, 2026-12-12): a job is an agent_tasks row of kind "computer";
    # what it made is kept here behind an unguessable link.
    "ALTER TABLE agent_tasks ADD COLUMN IF NOT EXISTS computer JSON",
    """CREATE TABLE IF NOT EXISTS computer_files (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        task_id INTEGER NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
        token VARCHAR(40) NOT NULL UNIQUE,
        filename VARCHAR(120) NOT NULL,
        mime VARCHAR(80) NOT NULL,
        size INTEGER NOT NULL,
        data BYTEA NOT NULL,
        created_at TIMESTAMP DEFAULT NOW(),
        opens INTEGER DEFAULT 0
    )""",
    "CREATE INDEX IF NOT EXISTS idx_computer_files_user ON computer_files (user_id)",
    "CREATE INDEX IF NOT EXISTS idx_computer_files_task ON computer_files (task_id)",
    "CREATE INDEX IF NOT EXISTS idx_reminders_user ON reminders (user_id)",
    # Daily rhythm (2026-09-22): per-user check-in level + interval (water) reminders
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS checkin_level VARCHAR(10)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS training_paused_until TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS training_pause_reason VARCHAR(100)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS water_offer_status VARCHAR(10)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS water_offered_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS card_setup_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS card_opened_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS card_explained_at TIMESTAMP",
    "ALTER TABLE reminders ADD COLUMN IF NOT EXISTS every_hours INTEGER",
    "ALTER TABLE reminders ADD COLUMN IF NOT EXISTS window_start VARCHAR(5)",
    "ALTER TABLE reminders ADD COLUMN IF NOT EXISTS window_end VARCHAR(5)",
    # Interval-ping gate v2 (2026-10-27, user 77: 9h with no water ping): first gate of the current slide
    "ALTER TABLE reminders ADD COLUMN IF NOT EXISTS deferred_since TIMESTAMP",
    # Integrations (OAuth: gcal, strava, bcourses, wearables) — one row per
    # (user, provider). Tokens stored as Fernet ciphertext (never plaintext). meta
    # holds sync tokens / feed urls / last_error / the in-flight connect nonce. The
    # UNIQUE matches models.Integration.__table_args__ so create_all and migrate agree.
    """CREATE TABLE IF NOT EXISTS integrations (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        provider VARCHAR(16) NOT NULL,
        status VARCHAR(16) NOT NULL DEFAULT 'pending',
        access_token TEXT,
        refresh_token TEXT,
        expires_at TIMESTAMP,
        scopes TEXT,
        external_id VARCHAR(64),
        meta JSONB DEFAULT '{}'::jsonb,
        created_at TIMESTAMP DEFAULT NOW(),
        updated_at TIMESTAMP DEFAULT NOW(),
        UNIQUE (user_id, provider)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_integrations_user ON integrations (user_id)",
    "CREATE INDEX IF NOT EXISTS idx_integrations_provider_status ON integrations (provider, status)",
    # Part 2a — wearable daily summaries (Google Health API: Fitbit / Pixel Watch). One row per (user, provider, local day). The
    # UNIQUE matches models.WearableDay.__table_args__ so create_all and migrate agree.
    """CREATE TABLE IF NOT EXISTS wearable_days (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        provider VARCHAR(16) NOT NULL,
        day VARCHAR(10) NOT NULL,
        steps INTEGER,
        calories_out INTEGER,
        active_minutes INTEGER,
        resting_hr INTEGER,
        hrv_rmssd DOUBLE PRECISION,
        sleep_minutes INTEGER,
        sleep_start TIMESTAMP,
        sleep_end TIMESTAMP,
        sleep_efficiency INTEGER,
        synced_at TIMESTAMP DEFAULT NOW(),
        UNIQUE (user_id, provider, day)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_wearable_days_user ON wearable_days (user_id)",
    # Part 1 — synced calendar events reuse the events table. Add display/upsert
    # columns; the UNIQUE(user_id, source, external_id) is the calendar upsert key
    # (existing regex/model rows have external_id NULL → never collide). Matches
    # models.Event.__table_args__ so create_all and migrate agree.
    "ALTER TABLE events ADD COLUMN IF NOT EXISTS title VARCHAR(300)",
    "ALTER TABLE events ADD COLUMN IF NOT EXISTS external_id VARCHAR(200)",
    "ALTER TABLE events ADD COLUMN IF NOT EXISTS all_day BOOLEAN DEFAULT FALSE",
    # ADD CONSTRAINT has no IF NOT EXISTS in Postgres; already_applied() pre-checks the
    # constraint name so a current schema skips it WITHOUT taking a lock (deploy hardening).
    "ALTER TABLE events ADD CONSTRAINT uq_events_user_source_external UNIQUE (user_id, source, external_id)",
    # 2026-12-14 (user 133): a Google event whose "<calendar_id>:<event_id>" ran to 208 characters failed the
    # 200 limit, and the whole calendar's sync with it (StringDataRightTruncation, every 30 minutes).
    "ALTER TABLE events ALTER COLUMN external_id TYPE VARCHAR(512)",
    "ALTER TABLE events ALTER COLUMN series_id TYPE VARCHAR(512)",
    # Meal grouping (2026-09-27): items logged in one log_meal batch share a group id so a
    # whole meal can be moved/deleted as a unit (manage_log scope='meal'). Legacy rows keep
    # NULL and are treated as ungrouped (operate on just that row). Idempotent.
    "ALTER TABLE meals ADD COLUMN IF NOT EXISTS meal_group_id VARCHAR(36)",
    # meal_parts.py (2026-12-26): the amount eaten and the numbers it was multiplied from. Nullable; no backfill.
    "ALTER TABLE meals ADD COLUMN IF NOT EXISTS parts JSON",
    # food_reference.py: numbers read off a label or a maker's page, kept for the next person who logs that food.
    """CREATE TABLE IF NOT EXISTS known_foods (
        id SERIAL PRIMARY KEY,
        key VARCHAR(300) NOT NULL,
        unit_key VARCHAR(40) NOT NULL,
        name VARCHAR(200) NOT NULL,
        amount DOUBLE PRECISION NOT NULL,
        unit VARCHAR(40) NOT NULL,
        calories DOUBLE PRECISION,
        protein_g DOUBLE PRECISION,
        carbs_g DOUBLE PRECISION,
        fat_g DOUBLE PRECISION,
        basis VARCHAR(12),
        source VARCHAR(200),
        times INTEGER DEFAULT 1,
        first_at TIMESTAMP DEFAULT NOW(),
        last_at TIMESTAMP DEFAULT NOW()
    )""",
    "CREATE INDEX IF NOT EXISTS ix_known_foods_key ON known_foods (key)",
    # photo_keep.py: a texted photo, kept a few hours so a correction can look at it again.
    """CREATE TABLE IF NOT EXISTS kept_photos (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at TIMESTAMP DEFAULT NOW(),
        media_type VARCHAR(40) NOT NULL,
        size INTEGER NOT NULL,
        caption TEXT,
        data BYTEA NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS ix_kept_photos_user_id ON kept_photos (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_kept_photos_created_at ON kept_photos (created_at)",
    "CREATE INDEX IF NOT EXISTS idx_meals_user_group ON meals (user_id, meal_group_id)",
    # One number (2026-09-28): messages parked on an opted-in user's iMessage line
    # during a Photon outage, delivered by held_outbound.drain once it recovers.
    # Matches models.HeldOutbound so create_all and migrate agree on a fresh DB.
    """CREATE TABLE IF NOT EXISTS held_outbound (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        phone VARCHAR(20) NOT NULL,
        body TEXT NOT NULL,
        message_type VARCHAR(30) DEFAULT 'freeform',
        reply_to_sid VARCHAR(80),
        status VARCHAR(12) DEFAULT 'held',
        attempts INTEGER DEFAULT 0,
        last_error VARCHAR(300),
        message_ids JSON,
        created_at TIMESTAMP,
        next_attempt_at TIMESTAMP,
        expires_at TIMESTAMP NOT NULL,
        sent_at TIMESTAMP
    )""",
    "CREATE INDEX IF NOT EXISTS ix_held_outbound_user_id ON held_outbound (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_held_outbound_status ON held_outbound (status)",
    # Connecting integrations proactively (2026-10-02, connect_offers.py): the Google
    # account the coach was told, when the founder allowlisted it, the once-only offer ledger.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS google_email VARCHAR(200)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS google_allowlisted_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS connect_offers JSON",
    # Calendar write-back confirm step held in code (2026-10-02): the model wrote an 8am
    # block for a bare "8" said at 4am without reflecting it back. The staged proposal
    # lives here; confirmed=true is honoured only against it, in a later turn.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS pending_calendar_event JSON",
    # Multiple Google accounts per provider (2026-10-02): the primary row keeps account='';
    # a second calendar login gets its own row. Unique key widens to include it.
    "ALTER TABLE integrations ADD COLUMN IF NOT EXISTS account VARCHAR(64) NOT NULL DEFAULT ''",
    "ALTER TABLE integrations DROP CONSTRAINT IF EXISTS uq_integrations_user_provider",
    # Prod's original key was created by the raw CREATE TABLE's UNIQUE(user_id, provider) and
    # Postgres named it integrations_user_id_provider_key — not the model's name above. Live
    # 2026-10-02: the first drop was a no-op there and the old key still blocked a second row.
    "ALTER TABLE integrations DROP CONSTRAINT IF EXISTS integrations_user_id_provider_key",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_integrations_user_provider_account ON integrations (user_id, provider, account)",
    "CREATE INDEX IF NOT EXISTS ix_held_outbound_next_attempt_at ON held_outbound (next_attempt_at)",
    # Layered wake model (wake_model.py): per-event "last seen on their phone" stamp
    # (inbound text / tapback / workout-card open). Nullable; no backfill.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_active_at TIMESTAMP",
    # Archive & restart (account_lifecycle.py, 2026-10-05): archived accounts keep every
    # row; the real number parks in archived_phone while `phone` holds the sentinel.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS archived_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS archived_phone VARCHAR(20)",
    # Stale-tick skip (stale_skip.py, 2026-10-05): state fingerprint + shadow verdict +
    # model-declared recheck time per heartbeat tick. Nullable; no backfill.
    "ALTER TABLE heartbeat_ticks ADD COLUMN IF NOT EXISTS fingerprint VARCHAR(32)",
    "ALTER TABLE heartbeat_ticks ADD COLUMN IF NOT EXISTS stale_would_skip BOOLEAN DEFAULT FALSE",
    "ALTER TABLE heartbeat_ticks ADD COLUMN IF NOT EXISTS recheck_at TIMESTAMP",
    # Dormant-user backoff (stale_skip.backoff_verdict, 2026-10-22): shadow verdict per tick.
    "ALTER TABLE heartbeat_ticks ADD COLUMN IF NOT EXISTS backoff_would_skip BOOLEAN DEFAULT FALSE",
    "ALTER TABLE heartbeat_ticks ADD COLUMN IF NOT EXISTS screen_verdict VARCHAR(12)",
    # turn_context.finish: what the coach did on a saved turn (tool calls + reply), beside what it saw.
    "ALTER TABLE turn_contexts ADD COLUMN IF NOT EXISTS actions BYTEA",
    # job_clock.py: when each long-interval job last started, so a deploy resumes its timer.
    # cache_keepalive.py: prefix changes and the midnight-UTC probes (scripts/cache_midnight_report.py).
    """CREATE TABLE IF NOT EXISTS cache_events (
        id SERIAL PRIMARY KEY,
        created_at TIMESTAMP DEFAULT NOW(),
        kind VARCHAR(20),
        site VARCHAR(60),
        server_tools BOOLEAN,
        read_tokens INTEGER,
        write_tokens INTEGER,
        detail VARCHAR(200)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_cache_events_created ON cache_events (created_at)",
    """CREATE TABLE IF NOT EXISTS scheduler_runs (
        job_id VARCHAR(60) PRIMARY KEY,
        last_started_at TIMESTAMP
    )""",
    # Onboarding restructure PR 1 (2026-10-09): wake/sleep pinned by code from a vague
    # answer is a stated guess — the summary says so and the coach can fix it later.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS sleep_estimated BOOLEAN DEFAULT FALSE",
    # Onboarding restructure PR 2 (2026-10-09): the setup sequence keys off completion time.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS onboarding_completed_at TIMESTAMP",
    # Onboarding restructure PR 4 (2026-10-09): per-day / multi-select training times.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS workout_times JSON",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS program JSON",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS goal_record JSON",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS current_place JSON",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS school_calendar JSON",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS training_decisions JSON",
    # Referral codes (referrals.py, 2026-10-27): code per user, who referred them, what
    # they typed on the site. Codes are generated in Python (referrals.backfill /
    # ensure_code), not here.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS referral_code VARCHAR(16)",
    # Plain voice (plain_voice.py, 2026-11-09): per-user override of the age gate; NULL = by age.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS plain_voice BOOLEAN",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS referred_by_user_id INTEGER",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS referral_code_entered VARCHAR(32)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_users_referral_code ON users (referral_code)",
    "CREATE INDEX IF NOT EXISTS idx_users_referred_by ON users (referred_by_user_id)",
    # The invite flow (invites.py, 2026-12-11): when the inviter was told a friend finished setup.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS invite_join_notified_at TIMESTAMP",
    # Repeating-event awareness (calendar series delete/move, 2026-10-27): the Google
    # master id for every synced instance. Rows synced before this are backfilled from the
    # instance id ('<master>_<UTC start>') by agent_tools._series_id_of until a full resync.
    "ALTER TABLE events ADD COLUMN IF NOT EXISTS series_id VARCHAR(200)",
    "ALTER TABLE events ADD COLUMN IF NOT EXISTS guests INTEGER",
    "CREATE INDEX IF NOT EXISTS idx_events_series ON events (user_id, series_id)",
    # Engaged-day retention (admin_engagement.py, 2026-10-27): presence events per user per
    # local day — card opens / tapbacks / stat-card views leave no Message row and
    # users.last_active_at keeps only the latest stamp. Upserted by activity_days.record.
    """CREATE TABLE IF NOT EXISTS activity_days (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        day VARCHAR(10) NOT NULL,
        signal VARCHAR(16) NOT NULL,
        first_at TIMESTAMP NOT NULL,
        last_at TIMESTAMP NOT NULL,
        count INTEGER DEFAULT 1,
        CONSTRAINT uq_activity_days_user_day_signal UNIQUE (user_id, day, signal)
    )""",
    "CREATE INDEX IF NOT EXISTS ix_activity_days_user_id ON activity_days (user_id)",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS effect VARCHAR(16)",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS edited_from TEXT",
    # What a photo showed, kept on their message so later turns can read it (photo_notes.py, 2026-12-27).
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS image_note TEXT",
    # Inbound kinds steps 7+8 (2026-11-14): a poll vote's Photon id is
    # `${pollGuid}:${phone}:${optionUUID}:selected:${ms}` ≈ 120 chars. The first live vote hit
    # StringDataRightTruncation on messages.provider_sid VARCHAR(80) (500, no reply) and the
    # idempotency claim on processed_messages.message_sid VARCHAR(64) failed open. Widening a
    # varchar is a catalog-only change in Postgres (no table rewrite).
    "ALTER TABLE messages ALTER COLUMN provider_sid TYPE VARCHAR(200)",
    "ALTER TABLE reminders ADD COLUMN IF NOT EXISTS held_reason VARCHAR(160)",
    "ALTER TABLE reminders ADD COLUMN IF NOT EXISTS held_until TIMESTAMP",
    # A reminder tied to something they do (reminders.follow_logged). Matches models.Reminder.
    "ALTER TABLE reminders ADD COLUMN IF NOT EXISTS follows VARCHAR(10)",
    "ALTER TABLE reminders ADD COLUMN IF NOT EXISTS follow_delay_min INTEGER",
    "ALTER TABLE reminders ADD COLUMN IF NOT EXISTS follows_from VARCHAR(5)",
    "ALTER TABLE reminders ADD COLUMN IF NOT EXISTS followed_at TIMESTAMP",
    # A school's own term dates, shared by its students (school_terms.py). Matches models.School.
    """CREATE TABLE IF NOT EXISTS schools (
        id SERIAL PRIMARY KEY,
        domain VARCHAR(120) NOT NULL UNIQUE,
        name VARCHAR(120),
        aliases JSON,
        academic_calendar JSON,
        source_url VARCHAR(500),
        status VARCHAR(20) DEFAULT 'ok',
        note VARCHAR(300),
        checked_at TIMESTAMP,
        created_at TIMESTAMP
    )""",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS reply_to_sid VARCHAR(200)",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS tapback VARCHAR(16)",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS tapback_at TIMESTAMP",
    # Which part of Cued sent an outbound text, when its type does not say (went_out.py).
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS sender VARCHAR(24)",
    "ALTER TABLE processed_messages ALTER COLUMN message_sid TYPE VARCHAR(200)",
    "ALTER TABLE held_outbound ALTER COLUMN reply_to_sid TYPE VARCHAR(200)",
    # Polls: every send_poll attempt + the gate's answer (2026-11-18 watch — refusals were log-only).
    """CREATE TABLE IF NOT EXISTS poll_attempts (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id),
        source VARCHAR(20) NOT NULL,
        title VARCHAR(200),
        topic VARCHAR(80),
        ok BOOLEAN NOT NULL,
        result TEXT,
        created_at TIMESTAMP DEFAULT NOW()
    )""",
    "CREATE INDEX IF NOT EXISTS ix_poll_attempts_user_id ON poll_attempts (user_id)",
    # The site's "occupation?" sign-up row (2026-11-14): occupation already has a column;
    # the school rides on its own for the profiles-by-school work.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS school VARCHAR(200)",
    # Role and place, declared at sign-up (person.py, 2026-12-04).
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS occupation_kind VARCHAR(20)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS job VARCHAR(200)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS place_id VARCHAR(40)",
    # How long the food on a pantry line keeps, read once by a small model (pantry_keeps.py, 2026-12-24).
    "ALTER TABLE pantry ADD COLUMN IF NOT EXISTS keeps_days INTEGER",
    # The share card: their picked style, their last comparisons, when the lineup went (workouts/share_send.py, 2026-12-27).
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS share_card JSON",
    # Texts with a safety word in them, waiting for the coach's next reply turn (safety_mentions.py, 2026-12-28).
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS safety_mentions JSON",
    # Everything else the watch sends for a day (wearable_full.py, 2026-12-29). Nullable; filled by the next syncs.
    "ALTER TABLE wearable_days ADD COLUMN IF NOT EXISTS detail JSON",
    # Their phone in light or dark, as a page of ours saw it; card pictures follow it (card_theme.py, 2026-12-29).
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS card_theme VARCHAR(8)",
    # The language they asked to be texted in (language.py, 2026-12-30): a tag like 'es' or 'zh-Hans'; NULL = English.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS language VARCHAR(20)",
    # The coach's fixes for which exercise a name is, per person (workouts/exercise_links.py, 2026-12-30). Nullable.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS exercise_links JSON",
    # Reply time on the admin console (turn_latency.py, 2026-12-13): the TURN_LATENCY log
    # line, kept — Railway log retention can't answer "how fast do we reply, per person".
    """CREATE TABLE IF NOT EXISTS turn_latencies (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at TIMESTAMP DEFAULT NOW(),
        path VARCHAR(20),
        messages INTEGER,
        wait_s DOUBLE PRECISION,
        prelude_s DOUBLE PRECISION,
        loop_s DOUBLE PRECISION,
        send_s DOUBLE PRECISION,
        total_s DOUBLE PRECISION,
        model_calls INTEGER,
        model_s DOUBLE PRECISION,
        tool_s DOUBLE PRECISION
    )""",
    "CREATE INDEX IF NOT EXISTS ix_turn_latencies_user_id ON turn_latencies (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_turn_latencies_created_at ON turn_latencies (created_at)",
    # The team dashboard's own logins (team_auth.py, 2026-12-22): one row per teammate and one
    # per signed-in browser. Hashes only: the password, the unused invite link, the session token.
    """CREATE TABLE IF NOT EXISTS team_members (
        id SERIAL PRIMARY KEY,
        email VARCHAR(200) NOT NULL UNIQUE,
        name VARCHAR(100) NOT NULL,
        password_hash TEXT,
        invite_token_hash VARCHAR(64),
        invite_expires_at TIMESTAMP,
        created_at TIMESTAMP DEFAULT NOW(),
        last_login_at TIMESTAMP,
        disabled_at TIMESTAMP
    )""",
    "CREATE INDEX IF NOT EXISTS ix_team_members_invite_token_hash ON team_members (invite_token_hash)",
    """CREATE TABLE IF NOT EXISTS team_sessions (
        id SERIAL PRIMARY KEY,
        member_id INTEGER NOT NULL REFERENCES team_members(id) ON DELETE CASCADE,
        token_hash VARCHAR(64) NOT NULL UNIQUE,
        created_at TIMESTAMP DEFAULT NOW(),
        last_seen_at TIMESTAMP DEFAULT NOW(),
        expires_at TIMESTAMP NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS ix_team_sessions_member_id ON team_sessions (member_id)",
    # "Show in English" on the admin person page (admin_translate.py, 2026-12-30): the English of a text, made
    # when the founder clicks, for him to read. Goes with its message; the coach never reads it.
    """CREATE TABLE IF NOT EXISTS message_translations (
        message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
        english TEXT,
        is_english BOOLEAN NOT NULL DEFAULT FALSE,
        source_hash VARCHAR(16),
        model VARCHAR(60),
        created_at TIMESTAMP DEFAULT NOW()
    )""",
]

def wait_for_db(retries=10, delay=3):
    for attempt in range(1, retries + 1):
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            logger.info("Database is ready.")
            return
        except Exception as e:
            logger.warning(f"DB not ready (attempt {attempt}/{retries}): {e}")
            if attempt < retries:
                time.sleep(delay)
    raise SystemExit("Could not connect to the database after multiple retries.")

import re

# ─── Lock discipline (incident 2026-09-11) ────────────────────────────────────
# ALTER TABLE takes an ACCESS EXCLUSIVE lock — even to discover the column already
# exists. At deploy, one app connection left "idle in transaction" made this runner
# wait 14 minutes on `users`, and EVERY users read (admin, heartbeat, inbound turns)
# queued behind the pending ALTER: a table-wide stall dressed as a "stuck build".
#   1. Pre-check via information_schema: an already-applied statement is skipped
#      WITHOUT requesting the lock.
#   2. lock_timeout: a statement that can't get its lock in LOCK_TIMEOUT fails
#      instead of queueing the world; retried LOCK_RETRIES times with a pause.
#   3. Still blocked → raise → boot fails LOUDLY (Procfile `&&`), the previous
#      container keeps serving, and the deployment shows FAILED — not BUILDING.
LOCK_TIMEOUT = "15s"
LOCK_RETRIES = 3
LOCK_RETRY_PAUSE_S = 5

_ADD_COLUMN = re.compile(r"ALTER\s+TABLE\s+(\w+)\s+ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)", re.I)
_ALTER_TYPE = re.compile(r"ALTER\s+TABLE\s+(\w+)\s+ALTER\s+COLUMN\s+(\w+)\s+TYPE\s+VARCHAR\((\d+)\)", re.I)
# ADD CONSTRAINT <name> (UNIQUE/CHECK/...) — no IF NOT EXISTS exists for these, so
# pre-check the constraint name and skip without a lock when it already exists.
_ADD_CONSTRAINT = re.compile(r"ALTER\s+TABLE\s+(\w+)\s+ADD\s+CONSTRAINT\s+(\w+)\s+", re.I)


# DROP CONSTRAINT IF EXISTS <name> (non-FK, e.g. a unique key being widened): pre-check
# pg_constraint and skip without a lock once it's gone.
_DROP_CONSTRAINT = re.compile(r"ALTER\s+TABLE\s+(\w+)\s+DROP\s+CONSTRAINT\s+IF\s+EXISTS\s+(\w+)\s*$", re.I)


_FK_CONSTRAINT = re.compile(
    r"ALTER\s+TABLE\s+(\w+)\s+(?:DROP\s+CONSTRAINT\s+IF\s+EXISTS|ADD\s+CONSTRAINT)\s+(\w+_fkey)\b"
    r"(?:.*?ON\s+DELETE\s+(SET\s+NULL|CASCADE|RESTRICT|NO\s+ACTION))?", re.I | re.S)


def _fk_pair_target_rule(sql: str):
    """The DROP/ADD CONSTRAINT pair is one logical change; the DROP line carries no
    rule, so find the matching ADD in MIGRATIONS to know the intended delete rule."""
    m = _FK_CONSTRAINT.search(sql)
    if not m:
        return None, None
    name, rule = m.group(2), m.group(3)
    if rule is None:
        for other in MIGRATIONS:
            om = _FK_CONSTRAINT.search(other)
            if om and om.group(2) == name and om.group(3):
                rule = om.group(3)
                break
    return name, (rule.upper().replace("  ", " ") if rule else None)


def already_applied(conn, sql: str):
    """Return a reason string when `sql` is provably already applied (so it can be
    skipped without touching any lock), else None. Pre-checked shapes: ADD COLUMN,
    ALTER COLUMN TYPE VARCHAR(n), and the DROP/ADD FOREIGN KEY pair (which locks
    BOTH tables — the referenced `users` included). CREATE … IF NOT EXISTS already
    checks before locking."""
    fk_name, fk_rule = _fk_pair_target_rule(sql)
    if fk_name:
        row = conn.execute(text(
            "SELECT delete_rule FROM information_schema.referential_constraints WHERE constraint_name=:n"),
            {"n": fk_name.lower()}).first()
        if row and fk_rule and row[0].upper() == fk_rule:
            return f"constraint {fk_name} already ON DELETE {fk_rule}"
        return None
    m = _DROP_CONSTRAINT.search(sql.strip())
    if m and not m.group(2).lower().endswith("_fkey"):
        row = conn.execute(text("SELECT 1 FROM pg_constraint WHERE conname=:n"), {"n": m.group(2).lower()}).first()
        return None if row else f"constraint {m.group(2)} already dropped"
    m = _ADD_COLUMN.search(sql)
    if m:
        table, col = m.group(1), m.group(2)
        row = conn.execute(text(
            "SELECT 1 FROM information_schema.columns WHERE table_name=:t AND column_name=:c"),
            {"t": table.lower(), "c": col.lower()}).first()
        return f"column {table}.{col} exists" if row else None
    m = _ALTER_TYPE.search(sql)
    if m:
        table, col, width = m.group(1), m.group(2), int(m.group(3))
        row = conn.execute(text(
            "SELECT character_maximum_length FROM information_schema.columns "
            "WHERE table_name=:t AND column_name=:c"), {"t": table.lower(), "c": col.lower()}).first()
        if row and row[0] is not None and row[0] >= width:
            return f"{table}.{col} already VARCHAR({row[0]})"
        return None
    m = _ADD_CONSTRAINT.search(sql)
    if m:
        table, name = m.group(1), m.group(2)
        row = conn.execute(text(
            "SELECT 1 FROM information_schema.table_constraints "
            "WHERE table_name=:t AND constraint_name=:n"),
            {"t": table.lower(), "n": name.lower()}).first()
        return f"constraint {name} already on {table}" if row else None
    return None


def _is_lock_timeout(err: Exception) -> bool:
    msg = str(err).lower()
    return "lock timeout" in msg or "lock_not_available" in msg or "canceling statement due to lock timeout" in msg


def run_migrations(*, sleep=time.sleep):
    """Apply every idempotent statement in MIGRATIONS. Importable so the suite
    can run it against a test DB (guarded below so `import migrate` has no side
    effects).

    Raises if any statement fails for a reason OTHER than "already exists" — a
    genuine failure must stop the caller (boot), not get logged and ignored.
    Deploy runs this before the app starts (see Procfile); an uncaught raise
    here exits non-zero and blocks the app from serving with a half-applied
    schema. Lock discipline: see the block above."""
    failures = []
    with engine.connect() as conn:
        conn.execute(text(f"SET lock_timeout = '{LOCK_TIMEOUT}'"))
        conn.commit()
        for sql in MIGRATIONS:
            try:
                reason = already_applied(conn, sql)
            except Exception as e:  # a pre-check failure never blocks the migration itself
                logger.warning(f"PRECHECK failed ({e}) — executing: {sql[:60]}...")
                reason = None
            if reason:
                logger.info(f"SKIP ({reason}, no lock): {sql[:60]}...")
                continue
            for attempt in range(1, LOCK_RETRIES + 1):
                try:
                    conn.execute(text(sql))
                    conn.commit()
                    logger.info(f"OK: {sql[:60]}...")
                    break
                except Exception as e:
                    conn.rollback()
                    if "already exists" in str(e).lower():
                        logger.info(f"SKIP (already exists): {sql[:60]}...")
                        break
                    if _is_lock_timeout(e) and attempt < LOCK_RETRIES:
                        logger.warning(f"LOCK_TIMEOUT attempt {attempt}/{LOCK_RETRIES} — another session "
                                       f"holds a lock on this table (check pg_stat_activity for 'idle in "
                                       f"transaction'); retrying in {LOCK_RETRY_PAUSE_S}s: {sql[:60]}...")
                        sleep(LOCK_RETRY_PAUSE_S)
                        continue
                    logger.error(f"FAILED: {sql[:60]}... — {e}")
                    failures.append((sql, e))
                    break
    logger.info("Migration complete.")
    if failures:
        raise RuntimeError(
            f"{len(failures)} migration statement(s) failed: "
            + "; ".join(f"{sql[:60]}... ({e})" for sql, e in failures)
        )


if __name__ == "__main__":
    wait_for_db()
    run_migrations()
