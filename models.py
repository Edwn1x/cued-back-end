import logging
from datetime import datetime, timezone, timedelta
from sqlalchemy import create_engine, Column, Integer, String, Text, Float, DateTime, Boolean, JSON, ForeignKey, UniqueConstraint, LargeBinary
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import declarative_base, sessionmaker, relationship
import config

logger = logging.getLogger("cued.models")

engine = create_engine(config.DATABASE_URL, echo=False)
Session = sessionmaker(bind=engine)
Base = declarative_base()


# What the sign-up form asked, so the coach reads the answer as what it is. The stored code ("none") was shown bare:
# "Experience: none" for a climber who trains ten hours a week and had tapped one chip on a general question (or
# skipped it: a blank is stored as "none" too). Production 2026-12-22 (user 135): the coach's first reply told him
# weighted pull-ups come after bodyweight ones; he was already doing them at +60 lb.
FORM_EXPERIENCE_WORDS = {"none": "just starting", "beginner": "under 6 months",
                         "intermediate": "6 months to 2 years", "advanced": "2+ years"}


def experience_line(value) -> str | None:
    """The profile line for the form's experience answer, in the form's own words. None when there is no value."""
    v = (value or "").strip()
    if not v:
        return None
    words = FORM_EXPERIENCE_WORDS.get(v.lower(), v)
    line = f'Sign-up form, "how long have you been training?": {words}'
    if v.lower() == "none":
        line += (" (a skipped question is stored as this too). One tap on a general question: it does not say what "
                 "they train or how far along they are at it")
    return line + "."



def _places_on(user) -> bool:
    """training_places.py: the places they train stand in for the Equipment and Gym lines (founder first)."""
    try:
        import training_places
        return training_places.on(user)
    except Exception:  # noqa: BLE001
        return False


def _places_lines(user) -> list:
    if not _places_on(user):
        return []
    try:
        import training_places
        return training_places.summary_lines(user)
    except Exception:  # noqa: BLE001
        return []

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    phone = Column(String(20), unique=True, nullable=False)
    name = Column(String(100), nullable=False)
    age = Column(Integer)
    gender = Column(String(20))  # male, female, non_binary, prefer_not_to_say
    occupation = Column(String(200))  # what they do — student, desk job, physical labor, etc.
    school = Column(String(200))  # which school, when the sign-up said student (2026-11-14; profiles by school are planned)
    # Declared at sign-up (person.py): the form's own choice, the job they typed, and the place
    # their school resolves to. NULL = not on file (a row from before 2026-12-04, or not said).
    occupation_kind = Column(String(20), default=None)      # student | working | both | other
    job = Column(String(200), default=None)
    place_id = Column(String(40), default=None)             # berkeley | other | none
    # where.py: where they are RIGHT NOW when it is not their usual place: {name, city, from, until,
    # set_at, usual_weather}. None = at their usual place.
    current_place = Column(JSON, default=None)
    goal = Column(String(200))  # comma-separated: fat_loss,muscle_building,etc.
    goal_other = Column(Text)  # freeform if they picked "other"
    biggest_obstacle = Column(String(50))  # consistency, nutrition, knowledge, time, motivation, injuries
    experience = Column(String(20))  # beginner, intermediate, advanced
    prior_coaching = Column(String(5))  # yes, no
    equipment = Column(String(100))  # full_gym, home_gym, bodyweight
    injuries = Column(Text)  # injuries or physical limitations
    # The onboarding extractor stores a plain-English phrase ("active — 8-10k steps,
    # basketball"), not an enum; prod was widened to 500 by hand long ago. Declared
    # here to match (a fresh DB at 20 chars fails the very first onboarding write).
    activity_level = Column(String(500))
    diet = Column(String(100))  # omnivore, vegetarian, vegan, etc.
    restrictions = Column(Text)  # allergies, dislikes
    cooking_situation = Column(String(500))  # cook_myself, dining_hall, mostly_eat_out, mix (prod width 500)
    meals_per_day = Column(String(5))  # 1-2, 3, 4+
    schedule = Column(Text)  # workout days/times, class schedule
    schedule_details = Column(Text)  # freeform: classes, work, commitments
    wake_time = Column(String(500), default=None)  # HH:MM, or a phrase from the extractor (prod width 500)
    wake_time_alt = Column(String(10), default=None)  # HH:MM — secondary wake time (e.g. 12:00 on off days)
    wake_days_alt = Column(String(50), default=None)  # comma-separated days that use wake_time_alt (e.g. "mon,wed,fri")
    sleep_time = Column(String(500), default=None)  # HH:MM, or a phrase (prod width 500)
    sleep_estimated = Column(Boolean, default=False)  # wake/sleep pinned by code from a vague answer ("hella late") — a stated guess, not their words
    sleep_quality = Column(String(20))  # great, okay, poor, terrible
    stress_level = Column(String(20))  # low, moderate, high, very_high
    workout_time = Column(String(50), default=None)  # HH:MM or "afternoon, varies 14:00-16:00…" (prod width 50)
    workout_times = Column(JSON, default=None)  # {"slots": [HH:MM,…]} or {"by_day": {"mon": HH:MM,…}} (training_time.py); workout_time stays the primary
    workout_days = Column(String(100))  # comma-separated: mon,tue,wed,etc.
    height_ft = Column(Integer)
    height_in = Column(Integer)
    weight_lbs = Column(Float)
    body_fat_pct = Column(Float)  # optional, if they know it
    wearable = Column(String(50))  # apple_watch, oura, garmin, none
    motivation = Column(Text)  # why they want coaching — personal touch
    active = Column(Boolean, default=True)
    # Archive & restart (account_lifecycle.py, 2026-10-05): the founder wants to keep
    # every row of an old account AND start a brand-new one from the same number.
    # Archiving releases the number — `phone` becomes the sentinel "archived-<id>"
    # (unique, ≤20 chars) and the real E.164 moves here — so the next inbound from
    # that phone matches no user and the normal sign-up path runs from zero.
    # Restore swaps them back (refused while another row holds the number).
    archived_at = Column(DateTime, default=None)
    archived_phone = Column(String(20), default=None)
    unanswered_count = Column(Integer, default=0)  # increments on outbound questions with no reply; resets on any reply
    communication_style = Column(Text, default=None)  # auto-derived tone descriptor, updated after enough exchanges
    food_context = Column(Text, default=None)  # what they actually have/eat — fridge contents, nearby restaurants, go-to orders
    calorie_target = Column(Integer, default=None)  # computed daily calorie target
    protein_target = Column(Integer, default=None)  # computed daily protein target (grams)
    # Bounded user override (2026-09-14): when the user picks a number within ±15% of
    # the computed one, calorie_target/protein_target hold THEIR pick, these keep the
    # computed pair beside it, and targets_source says whose number it is.
    calorie_target_computed = Column(Integer, default=None)
    protein_target_computed = Column(Integer, default=None)
    targets_source = Column(String(16), default=None)  # 'computed' | 'user' | 'adaptive'
    reported_intake = Column(Integer, default=None)  # daily calories they say they EAT NOW (setup ask / set_targets current_intake); 0 = asked, doesn't know. Caps the first target at +20% (macro_calculator ramp)
    reported_protein_intake = Column(Integer, default=None)  # grams/day they say they eat now
    reported_maintenance = Column(Integer, default=None)  # a maintenance/TDEE they brought from their own tracking (macro_calculator.apply_target_override); centres the calorie band + seeds the adaptive cycle
    weigh_in_opt_out = Column(Boolean, default=False)   # "i don't own a scale" — never nudge
    queue_opt_in = Column(Boolean, default=False)        # §2.7: let the coach join the RSF line for them
    location_opt_out = Column(Boolean, default=False)    # §3.5: 'stop asking' for location pins
    targets_explained = Column(Boolean, default=False)  # True once the coach has explained the targets to the user
    confirmed_goal_priority = Column(String(50), default=None)  # "cutting" or "building" — set once user confirms
    confirmed_training_split = Column(String(500), default=None)  # "ppl", "upper_lower", … (prod width 500)
    confirmed_workout_time = Column(String(500), default=None)  # copied from workout_time at completion (prod width 500)
    confirmed_training_days = Column(String(100), default=None)  # user-confirmed days, e.g. "mon,tue,thu,fri,sat"
    pending_clarification_topic = Column(String(50), default=None)  # topic of unanswered onboarding question
    pending_clarification_answer = Column(Text, default=None)  # user's answer once received
    onboarding_step = Column(Integer, default=0)  # 0=not started, 1=hook sent, 2=collecting, 3=complete
    quiet_until = Column(DateTime, default=None)  # suppress outbound messages until this time (set when user says goodnight)
    user_timezone = Column(String(50), default="America/Los_Angeles")  # IANA timezone string
    memory = Column(Text, default=None)  # permanent extracted facts about the user — preferences, life events, PRs, etc.
    coaching_summary = Column(Text, default=None)  # rolling summary of coaching decisions and progress
    # Phase A memory architecture — categorized profile, per-call coaching points, summary watermark.
    # Helper read/write happens in memory.py; column-as-source-of-truth rule keeps weight/diet/etc. out of this JSON.
    user_profile_memory = Column(JSON, default=None)  # {category: [{id, text, ts, uses, safety?}]} — see memory.py
    # Per-user menus the user sent to persist (dining hall / frat house / meal prep), so
    # "I ate the Wednesday burrito" logs from saved macros. See saved_menus.py.
    # {key: {name, items:[{item, calories?, protein_g?, carbs_g?, fat_g?, note?}], captured_at}}
    saved_menus = Column(JSON, default=None)
    # Sources on file: where THEIR stuff is posted (house menu page, a syllabus, a club
    # calendar) — [{id, name, url, purpose, recheck, added_at, last_checked_at}]. See sources.py.
    sources = Column(JSON, default=None)
    # Cross-turn image persistence (recent_media.py): a short, per-user record of the
    # last few inbound photos and what the coach read off them, so a later turn can say
    # "the photo you sent showed X" instead of re-asking or denying a pic was sent.
    # [{"at": iso, "caption": str, "summary": str}] — capped + TTL'd in context.
    recent_photos = Column(JSON, default=None)
    # The share card (workouts/share_send.py): the style they picked, the comparison keys of their last five cards,
    # when the lineup of all five went, and the local day of the last card nobody asked for.
    # {"style": "sticker", "recent": ["giraffe", "car"], "lineup_at": iso, "unasked_on": "2026-12-27"}
    share_card = Column(JSON, default=None)
    # Texts whose words can mean an injury, a condition, an allergy or a diet, waiting for the coach's next reply
    # turn to read them and decide what to keep (safety_mentions.py). A few entries at most.
    # [{"id": "ab12cd34", "at": iso, "msg": 123, "text": "their text", "matched": ["shoulder's killing me"]}]
    safety_mentions = Column(JSON, default=None)
    # Weather location (weather.py): per-user override for the morning-brief weather line
    # and the get_weather answer. Null → Berkeley default (config.WEATHER_DEFAULT_*). Set
    # via set_weather_location when the user says where they are ("I'm in LA this week").
    weather_lat = Column(Float, default=None)
    weather_lng = Column(Float, default=None)
    weather_place = Column(String(120), default=None)
    # Workout card delivery: True = send cards as a plain browser link (no Spectrum
    # extension needed to tap sets); False (default) = the Photon extension card. See
    # workouts/card.py + set_card_delivery.
    prefers_card_link = Column(Boolean, default=False)
    # Plain English instead of the campus slang (plain_voice.py): True / False by hand, None = by age.
    plain_voice = Column(Boolean, default=None)
    # The language they asked to be texted in (language.py): a tag like 'es' or 'zh-Hans'. None = English.
    language = Column(String(20), default=None)
    delivered_coaching_points = Column(Text, default=None)  # capped list of recommendations already given — prevents repetition
    last_compressed_message_id = Column(Integer, default=None)  # watermark for Phase B summary/raw-history boundary
    last_episodic_message_id = Column(Integer, default=None)  # Phase 5 watermark: episodic digest idempotency (independent of the summary watermark)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))

    calories_today = Column(Integer, default=0)  # running total for today
    protein_today = Column(Integer, default=0)
    carbs_today = Column(Integer, default=0)
    fat_today = Column(Integer, default=0)
    totals_date = Column(String(10), default=None)  # YYYY-MM-DD — the date these totals are for
    # Nutrition day rollover hour (local). 0 = midnight (default for everyone). A user
    # who explicitly asks ("count my after-midnight meals as yesterday") gets it shifted
    # via set_day_reset; timefmt.local_day_bounds is the single reader. Clamped 0–11.
    day_reset_hour = Column(Integer, default=0)
    # STOP opt-out (optout.py). opted_out = fully unsubscribed (no sends until any inbound
    # resumes them). pending_optout_confirm = they sent the STOP trigger and we're
    # awaiting their confirm (a second STOP opts out; "pause" pauses; anything else stays).
    opted_out = Column(Boolean, default=False)
    pending_optout_confirm = Column(Boolean, default=False)
    # Daily rhythm: how much proactive contact they asked for (set_checkin_level).
    # 'more' | 'normal' | 'less'; null = normal. Read by heartbeat._checkin_level.
    checkin_level = Column(String(10), default=None)
    # pause_training (training_pause.py): no beats / gym pings / gap nudges until this instant (naive UTC).
    training_paused_until = Column(DateTime, default=None)
    training_pause_reason = Column(String(100), default=None)
    # Water-reminder offer (water_offer.py): None = never offered | offered | yes | no | lapsed.
    water_offer_status = Column(String(10), default=None)
    water_offered_at = Column(DateTime, default=None)
    # Card setup (workouts/card_setup.py): when the extension framing was sent, when the
    # card page was first fetched (= the extension is installed), when the tour was sent.
    card_setup_at = Column(DateTime, default=None)
    # Setup sequence (setup_sequence.py): when onboarding completed (the summary went out).
    # The connect offers and the first card follow from here, in order, one at a time.
    onboarding_completed_at = Column(DateTime, default=None)
    card_opened_at = Column(DateTime, default=None)
    # 'light' / 'dark': their phone's appearance, as a page of ours saw it (card_theme.py). Card pictures are drawn in it.
    card_theme = Column(String(8), default=None)
    card_explained_at = Column(DateTime, default=None)
    # Layered wake model (wake_model.py): stamped (naive UTC) on EVERY inbound text or
    # tapback and EVERY workout-card open — the latest moment we saw them on their phone.
    # Unlike card_opened_at (first-ever, a setup marker) this is per-event. Read-only for
    # the heartbeat: the earliest activity today is the "they're up" wake signal.
    last_active_at = Column(DateTime, default=None)

    weigh_in_day = Column(String(10), default=None)  # "monday", "tuesday", etc. — user-picked weekly weigh-in day
    existing_tools = Column(Text, default=None)  # comma-separated apps/devices: "strava,whoop,apple_watch"
    tools_decision = Column(String(20), default=None)  # "integrate" | "acknowledged" | "none" (onboarding extractor vocabulary)
    # Logger bridge (food_logger.py): the food app they still log in, and whether they
    # are coexisting with it or have switched. Source of truth over any memory fact.
    food_logger = Column(String(30), default=None)         # myfitnesspal | mynetdiary | cronometer | loseit | macrofactor | other
    food_logger_status = Column(String(12), default=None)  # coexist | switched | None
    food_logger_since = Column(DateTime, default=None)     # when the current coexist spell began
    parity_suggested_at = Column(DateTime, default=None)   # the once-only "you can drop the app" line was rendered
    avg_steps = Column(Integer, default=None)  # average daily step count from onboarding
    current_split = Column(String(50), default=None)  # "ppl", "upper_lower", "full_body", "bro_split", "custom", "none"
    # Phase 1 split pointer: two facts + provenance. The last COMPLETED split day
    # and when, advanced only by code (split_pointer.advance_split_pointer). source
    # distinguishes a user-confirmed day from an inferred one (an unnamed "already
    # went" advance), so the model can hedge on inferred days and a named
    # correction overwrites an inferred same-day value. NOT a "today's workout"
    # field — the model derives that from the pointer at reasoning time.
    split_pointer_day = Column(String(30), default=None)
    split_pointer_at = Column(DateTime, default=None)
    split_pointer_source = Column(String(10), default=None)  # "confirmed" | "inferred"
    pending_photo_meal = Column(Text, default=None)  # JSON blob of initial photo estimate, cleared after user answers
    active_meal_id = Column(Integer, default=None)    # FK to meals.id — meal currently being discussed/refined
    active_meal_updated_at = Column(DateTime, default=None)  # last touch of the active meal context
    session_state = Column(JSON, default=None)  # {"status": "at_gym"|"logging_food"|"sleeping", "started_at": ISO, ...}
    # The user's OWN routine, per split day, overriding the global templates on the
    # workout card: {"push": [{"slug","label","sets","reps","default_weight","plate_step","rep_step"}], ...}.
    # Live 2026-09-22 (user 42): a pasted six-day PPL survived only as "follows PPL" —
    # the card would have shown the generic bench/incline/fly day. See workouts/templates.py.
    custom_templates = Column(JSON, default=None)
    # The user's OWN split as an ordered list of day keys — ["chest_biceps",
    # "back_triceps", "legs_shoulders"] — the cycle the card and the split pointer
    # walk. Live 2026-09-22 (user 43): a stated bro split survived only as the label
    # "bro_split", which mapped to nothing, so the card fell to full_body.
    split_days = Column(JSON, default=None)
    # The program the code built for them (workouts/program.py): split, days, times,
    # exercises, scheme, progression, cardio, constraints, rationale. The columns above
    # are mirrored FROM it; the brief and the loop's PROGRAM block render it.
    program = Column(JSON, default=None)
    # goals.py: {destination (their words), by, by_label, why, month{text,by}, week{text,by,sessions,food_days},
    # status, set_at, reviewed_at, their_words, history[]}. None = no goal on file.
    goal_record = Column(JSON, default=None)
    # school_calendar.py: their school's term dates, looked up once and confirmed by them (same shape as a
    # place profile's academic_calendar). None for Berkeley (its dates are in the profile) and non-students.
    school_calendar = Column(JSON, default=None)
    # Per-exercise NEXT targets from the post-session review (workouts/review.py):
    # {slug: {weight, reps, why, session_id, set_at, consumed}} — honoured once by
    # plan.next_targets, then marked consumed.
    training_decisions = Column(JSON, default=None)
    # Lifts the user has STATED ("i bench 135", "squat's around 185 for 5"):
    # {"bench_press": {"weight": 135, "reps": 5, "source": "model"|"onboarding", "at": iso}}.
    # workouts/calibrate.py turns these into the first card's numbers — for that lift
    # and for its family (bench → incline / fly / pushdown). Live 2026-09-15 (user 33):
    # a 137 lb never-trained woman got bench 135 on her first card and did 35.
    lift_anchors = Column(JSON, default=None)
    # The coach's fixes for which exercise a name is, for this person (workouts/exercise_links.py, 2026-12-30):
    # {key(name): {"name", "id", "label", "action", "code_had", "was", "why", "at"}}. The one matcher
    # (workouts/exercise_names.py) reads these before its own: "db bench" is their dumbbell bench press, their
    # "calf raise" is their own seated one and not the library's. None = no fixes.
    exercise_links = Column(JSON, default=None)
    # Exercise demos already shown to this user (exercise_demos.py): {canonical_key: true}.
    # A movement's one-time form link is offered only if its key isn't in here yet, then
    # marked so it never repeats. Null → nothing shown yet.
    seen_exercise_demos = Column(JSON, default=None)

    # Berkeley-specific profile fields
    which_gym = Column(String(50), default=None)         # rsf / dorm / apartment / off_campus
    meal_plan_status = Column(String(20), default=None)  # meal_plan / no_meal_plan / flex_only
    year = Column(String(20), default=None)              # freshman / sophomore / junior / senior / grad / other

    # Onboarding A/B tracking
    onboarding_hook_template = Column(String(50), default=None)  # which hook was assigned (for A/B analysis)
    first_reply_at = Column(DateTime, default=None)              # timestamp of first inbound message after hook

    # Waitlist (live site at cued.fit signs users up here before admin activates).
    # See plans/cued-memory-architecture-joyful-ullman.md — Waitlist Endpoint section.
    # User.active stays True for waitlist users; waitlist_status is the sole waitlist marker.
    email = Column(String(200), default=None)              # optional, validated only if present
    # The Google account their calendar / fitbit lives on (connect_offers.py). While the
    # OAuth app is in Testing, the founder must allowlist it before a link can work.
    google_email = Column(String(200), default=None)
    google_allowlisted_at = Column(DateTime, default=None)
    connect_offers = Column(JSON, default=None)             # {provider|provider_link: iso-ts} — once-only ledger
    # The calendar event the coach reflected back and is waiting on a "yes" for
    # (agent_tools.handle_create_calendar_event): confirm-before-write enforced in CODE.
    pending_calendar_event = Column(JSON, default=None)
    signup_source = Column(String(40), default=None)       # "hero"|"nav"|... — accept any string ≤40 chars; don't validate
    # Referral codes (referrals.py, 2026-10-27 frat challenge): their shareable code
    # ("NAU42", made at signup), who sent them (credited from the code typed on the site's
    # sign-up chat), and what they typed, matched or not.
    referral_code = Column(String(16), unique=True, default=None)
    referred_by_user_id = Column(Integer, default=None)
    referral_code_entered = Column(String(32), default=None)
    # The invite flow (invites.py): when the person who invited them was told they finished setup
    # (or when that notice was dropped). Naive UTC. NULL = not yet.
    invite_join_notified_at = Column(DateTime, default=None)
    waitlist_status = Column(String(20), default=None)     # None = not on waitlist (legacy + activated). "pending" = currently on waitlist.
    activated_at = Column(DateTime, default=None)          # stamped when admin promotes from waitlist; source of truth for "ever activated"

    # Feature state
    features_introduced = Column(JSON, default=None)   # {"food_photo": true, "receipt": true}
    coaching_branch = Column(String(30), default=None) # "training_nutrition" or "nutrition_only"
    seen_exercise_demos = Column(JSON, default=None)   # {"bench_press": true, ...}

    # Photon migration Phase 2 — outbound channel routing (read by sms._send_via_channel
    # in Phase 4A). preferred_channel is the ask; channel_failed_over is the code-owned
    # circuit breaker that drops a user back to SMS after a Photon send throws.
    preferred_channel = Column(String(10), default="sms")      # 'sms' | 'imessage'
    channel_failed_over = Column(Boolean, default=False)
    channel_failover_at = Column(DateTime, default=None)
    photon_user_id = Column(String(64), default=None)          # id returned by the Spectrum users API (Phase 4C)
    # Stamped (once) by the inbound pipeline on their first iMessage: the shared-pool
    # consent gate is open for this number. Waitlist (2026-09-19): written while they
    # are still pending, so activation goes blue first try; the admin tab reads it.
    imessage_opted_in_at = Column(DateTime, default=None)
    # The sign-up chat asks for the full name (for us — admin, email later). `name`
    # stays the FIRST name: it's what every hook template, trigger prompt and
    # transcript label injects, and the coach must never address someone by their
    # full name. /waitlist enforces the split in code (2026-09-20).
    full_name = Column(String(200), default=None)

    messages = relationship("Message", back_populates="user", order_by="Message.created_at")
    workouts = relationship("Workout", back_populates="user", order_by="Workout.date.desc()")
    meals = relationship("Meal", back_populates="user", order_by="Meal.eaten_at.desc()")
    weight_logs = relationship("WeightLog", back_populates="user", order_by="WeightLog.weighed_at.desc()")
    daily_logs = relationship("DailyLog", back_populates="user", order_by="DailyLog.date.desc()")

    @property
    def profile_summary(self):
        """Build a profile string for the LLM prompt context."""
        height_str = None
        if self.height_ft:
            height_str = f"{self.height_ft}'{self.height_in or 0}\""

        parts = [
            f"Name: {self.name}",
            f"Age: {self.age}" if self.age else None,
            f"Gender: {self.gender}" if self.gender and self.gender != "prefer_not_to_say" else None,
            f"Occupation: {self.occupation}" if self.occupation else None,
            f"School: {self.school}" if self.school else None,
            (f"Goal: {self.goal}" + (f" — {self.goal_other}" if self.goal_other else "")) if self.goal else None,
            f"Biggest obstacle: {self.biggest_obstacle}" if self.biggest_obstacle else None,
            (experience_line(self.experience) if __import__("trial").on("WHAT_THEY_TRAIN_ENABLED", self)
             else (f"Experience: {self.experience}" if self.experience else None)),
            f"Has worked with a coach before: {self.prior_coaching}" if self.prior_coaching else None,
            (None if _places_on(self) else (f"Equipment: {self.equipment}" if self.equipment else None)),
            f"Injuries/limitations: {self.injuries}" if self.injuries else None,
            f"Activity level outside gym: {self.activity_level}" if self.activity_level else None,
            f"Diet: {self.diet}" if self.diet else None,
            f"Restrictions: {self.restrictions}" if self.restrictions else None,
            f"Cooking situation: {self.cooking_situation}" if self.cooking_situation else None,
            f"Meals per day: {self.meals_per_day}" if self.meals_per_day else None,
            f"Workout days: {self.workout_days}" if self.workout_days else None,
            f"Schedule/commitments: {self.schedule_details}" if self.schedule_details else None,
            f"Wake time: {self.wake_time}, Bedtime: {self.sleep_time}" if self.wake_time or self.sleep_time else None,
            f"Sleep quality: {self.sleep_quality}" if self.sleep_quality else None,
            f"Stress level: {self.stress_level}" if self.stress_level else None,
            f"Workout time: {self.workout_time}" if self.workout_time else None,
            f"Height: {height_str}" if height_str else None,
            f"Weight: {self.weight_lbs}lbs" if self.weight_lbs else None,
            f"Body fat: ~{self.body_fat_pct}%" if self.body_fat_pct else None,
            f"Wearable: {self.wearable}" if self.wearable else None,
            f"Motivation: {self.motivation}" if self.motivation else None,
            f"Food context (actual foods/restaurants they use): {self.food_context}" if self.food_context else None,
            (None if _places_on(self) else (f"Gym: {self.which_gym}" if self.which_gym else None)),
            *(_places_lines(self)),
            f"Meal plan: {self.meal_plan_status}" if self.meal_plan_status else None,
            f"Year: {self.year}" if self.year else None,
            f"Coaching branch: {self.coaching_branch}" if self.coaching_branch else None,
            f"Pending clarification — coach asked about '{self.pending_clarification_topic}' and is waiting for answer" if self.pending_clarification_topic and not self.pending_clarification_answer else None,
            f"Clarification received — coach asked about '{self.pending_clarification_topic}', user answered: {self.pending_clarification_answer}" if self.pending_clarification_topic and self.pending_clarification_answer else None,
        ]
        return "\n".join(p for p in parts if p)


class InboundPending(Base):
    """A turn sitting in the in-memory inbound buffer, by phone. Written when the buffer
    is armed/appended, deleted when it flushes. Survives a deploy so the next process
    can see what the old one never finished (inbound_recovery.py)."""
    __tablename__ = "inbound_pending"
    phone = Column(String(20), primary_key=True)
    user_id = Column(Integer, nullable=False)
    first_message_id = Column(Integer)          # the inbound Message row that armed the turn
    has_image = Column(Boolean, default=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class Message(Base):
    __tablename__ = "messages"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    direction = Column(String(3), nullable=False)  # "in" or "out"
    body = Column(Text, nullable=False)
    message_type = Column(String(30))  # morning, breakfast, lunch, dinner, workout, post_workout, evening, freeform
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    # Photon migration Phase 2 — which pipe carried this row and whether it landed.
    # delivery_status='failed' is what the keystone reads (engagement_tracker.
    # increment_unanswered): a message we KNOW didn't land is never an unanswered
    # strike, so a relay outage can't masquerade as user churn.
    channel = Column(String(10), default="sms")            # 'sms' | 'imessage'
    # Outbound: the iMessage effect it was sent with, and the first wording when the coach edited it (own_texts.py).
    effect = Column(String(16))
    edited_from = Column(Text)
    # Inbound: one line saying what the photo they sent showed, written after the turn that read it (photo_notes.py).
    image_note = Column(Text)
    # Twilio SID or Photon message id. 200, not 80: a poll vote's Photon id is
    # `${pollGuid}:${phone}:${optionUUID}:selected:${ms}` ≈ 120 chars (live 2026-11-14: the first
    # vote 500'd on StringDataRightTruncation and never got a reply).
    provider_sid = Column(String(200), index=True)
    delivery_status = Column(String(12), default="sent")   # 'sent' | 'failed' | 'delivered'
    # Inbound: the provider_sid of the text they long-pressed and replied to, when they did (reply_target.py).
    reply_to_sid = Column(String(200))
    # Outbound: the tapback they put on this text, the latest one if they changed it (tapbacks.py).
    tapback = Column(String(16))
    tapback_at = Column(DateTime)
    # Outbound: the part of Cued that sent it when its type does not say ('nightly_recap' on the progress card that
    # follows a recap, 'heartbeat' on a check-in's poll). NULL = read by its type (went_out.py).
    sender = Column(String(24))

    user = relationship("User", back_populates="messages")


class UnknownInbound(Base):
    """An inbound on a channel from a handle that matches no User. Photon
    migration: the Business-tier trigger is "first unknown-phone inbound on the
    iMessage line" — a durable count, not a log memory. Full handle kept: it's
    a lead. Auto-surfaced by the admin console's table browser."""
    __tablename__ = "unknown_inbounds"

    id = Column(Integer, primary_key=True)
    handle = Column(String(200), nullable=False)       # E.164 phone or Apple-ID email
    channel = Column(String(10), default="imessage")   # 'imessage' | 'sms'
    body_preview = Column(String(200), default=None)
    received_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


def record_unknown_inbound(handle: str, channel: str, body: str | None = None) -> None:
    """Best-effort: bookkeeping must never take down the inbound route."""
    session = get_session()
    try:
        session.add(UnknownInbound(handle=handle, channel=channel,
                                   body_preview=(body or "")[:200] or None))
        session.commit()
    except Exception as e:  # noqa: BLE001
        session.rollback()
        logger.warning("UNKNOWN_INBOUND_RECORD_FAILED handle=…%s err=%s", (handle or "")[-4:], e)
    finally:
        session.close()


class Workout(Base):
    __tablename__ = "workouts"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    date = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    workout_type = Column(String(50))  # push, pull, legs, full_body, upper, lower, cardio, rest
    exercises = Column(JSON)  # list of {name, sets, reps, weight, notes}
    user_notes = Column(Text)  # what the user reported back
    ai_notes = Column(Text)  # coach's parsed observations
    completed = Column(Boolean, default=False)
    deleted_at = Column(DateTime, default=None)  # soft delete — filter via models.active()
    edits = Column(JSON, default=None)  # append-only manage_log edit audit: [{at,field,old,new}]

    user = relationship("User", back_populates="workouts")


class Meal(Base):
    __tablename__ = "meals"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    eaten_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))  # when the user actually ate it
    logged_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))  # when the system logged it
    description = Column(Text, nullable=False)  # "chicken burrito bowl from chipotle"
    calories = Column(Integer)
    protein_g = Column(Integer)
    carbs_g = Column(Integer)
    fat_g = Column(Integer)
    source = Column(String(20))  # "text" | "photo" | "app" (a diary screenshot from another logger — printed numbers)
    log_type = Column(String(30))  # "user_reported", "confirmed_suggestion", "app_reported"
    confidence = Column(String(10))  # "high", "medium", "low"
    notes = Column(Text)  # any clarifying details
    deleted_at = Column(DateTime, default=None)  # soft delete — filter via models.active()
    edits = Column(JSON, default=None)  # append-only manage_log edit audit: [{at,field,old,new}]
    meal_group_id = Column(String(36))  # items logged in one log_meal batch share this →
                                        # manage_log scope='meal' moves/deletes them as one unit
    # meal_parts.py: the amount eaten and the numbers it was multiplied from, when the meal was logged that way:
    # {"label", "eaten": {amount, unit, share?}, "ref": {amount, unit, calories, protein_g, carbs_g, fat_g, basis}}.
    # NULL for a row logged as finished numbers.
    parts = Column(JSON, default=None)

    user = relationship("User", back_populates="meals")


class KnownFood(Base):
    """A food's numbers as read off its label or its maker's own page when someone logged it (food_reference.py).
    Shared by everyone: a food and its printed numbers, nothing about who ate it. One row per food and unit."""
    __tablename__ = "known_foods"

    id = Column(Integer, primary_key=True)
    key = Column(String(300), nullable=False, index=True)      # the name's words, sorted: how two wordings meet
    unit_key = Column(String(40), nullable=False)               # the unit the numbers are per, in its compared form
    name = Column(String(200), nullable=False)
    amount = Column(Float, nullable=False)                      # the numbers below are for this much of `unit`
    unit = Column(String(40), nullable=False)
    calories = Column(Float)
    protein_g = Column(Float)
    carbs_g = Column(Float)
    fat_g = Column(Float)
    basis = Column(String(12))                                  # label | official
    source = Column(String(200))
    times = Column(Integer, default=1)                          # loggings with these same numbers
    first_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    last_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class KeptPhoto(Base):
    """A photo they texted, kept a few hours so the coach can look at it again when they correct what it read
    (photo_keep.py). Deleted after MEAL_PHOTO_KEEP_HOURS."""
    __tablename__ = "kept_photos"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), index=True)
    media_type = Column(String(40), nullable=False)
    size = Column(Integer, nullable=False)
    caption = Column(Text)
    data = Column(LargeBinary, nullable=False)


class TargetAdjustment(Base):
    """One row per adaptive cycle (adaptive_targets.apply_cycle), changed or not —
    the audit the coach explains from and the admin/profile pages show."""
    __tablename__ = "target_adjustments"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    old_target = Column(Integer)
    new_target = Column(Integer)
    changed = Column(Boolean, default=False)
    reason = Column(String(300))
    est_expenditure = Column(Integer)
    trend_delta_lbs = Column(Float)
    counted_days = Column(Integer)
    weighins = Column(Integer)


class Signal(Base):
    """Shared signal ledger (receipts, locations, …). `payload` is reduced at ingest —
    never raw coordinates. `expires_at` set → readers ignore after it."""
    __tablename__ = "signals"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    kind = Column(String(20), nullable=False)          # receipt | location | …
    ts = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    source = Column(String(30))
    payload = Column(JSON)
    expires_at = Column(DateTime)


class PantryItem(Base):
    __tablename__ = "pantry"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    item = Column(String(80), nullable=False)          # canonical (USDA description or normalized name)
    label = Column(String(80))                         # as printed / as the user says it
    qty = Column(Float)
    unit = Column(String(20))
    est_grams = Column(Float)
    protein_per_100g = Column(Float)
    kcal_per_100g = Column(Float)                      # from a stated/estimated total ÷ est_grams (stock_pantry)
    added_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    source = Column(String(10))                        # receipt | text | photo
    depleted_at = Column(DateTime)
    keeps_days = Column(Integer)                       # how long this kind of food stays good (pantry_keeps.py); None = not read yet


class GymOccupancy(Base):
    """Global (not per-user): one row per poll of the RSF crowd meter."""
    __tablename__ = "gym_occupancy"

    id = Column(Integer, primary_key=True)
    facility = Column(String(20), nullable=False)      # rsf_weights | rsf_cardio
    ts = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    pct = Column(Integer)
    est_wait_min = Column(Integer)
    raw = Column(JSON)


class Place(Base):
    """Seeded campus POIs (+ a per-user 'home'). walk_min_to_rsf precomputed; no maps
    API at message time."""
    __tablename__ = "places"

    id = Column(Integer, primary_key=True)
    slug = Column(String(40), nullable=False)
    name = Column(String(80))
    lat = Column(Float)
    lng = Column(Float)
    radius_m = Column(Integer, default=120)
    walk_min_to_rsf = Column(Integer)
    user_id = Column(Integer, ForeignKey("users.id"))  # NULL = global


class QueueTicket(Base):
    """RSF virtual-line tickets (series §2.6). One open ticket per user, max."""
    __tablename__ = "queue_tickets"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    ticket_id = Column(String(80), nullable=False)
    joined_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    est_wait_min = Column(Integer)
    summoned_at = Column(DateTime)
    left_at = Column(DateTime)
    status = Column(String(12), default="open")        # open | summoned | left | expired


class WorkoutSession(Base):
    """One planned/active/done session (the card). Sits beside the legacy
    `workouts` row; `SetLog` rows are the truth for sets."""
    __tablename__ = "workout_sessions"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    date = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    template_key = Column(String(30))            # push / pull / legs / upper / lower / full_body
    status = Column(String(12), default="planned")  # planned | active | done | abandoned | deleted (they had it removed)
    started_at = Column(DateTime)
    finished_at = Column(DateTime)
    card_session = Column(JSON)                  # sidecar card_session (edit() handle)
    card_message_id = Column(String(120))
    total_volume_lb = Column(Integer)
    pr_count = Column(Integer)
    # How it left planned/active: card (Finish tap) | text ('done') | reset (replaced with
    # a new card, sets kept) | replaced (new card, nothing logged) | stale (6h sweep).
    # Read by session_ops.recent_close_brief so the coach can say WHY a session ended.
    closed_via = Column(String(12))
    # The name the coach gave this card when the day's name does not say what the session is ("hangboard" on a pull
    # day). Empty: the session is called by its day, as every session was before 2026-12-28
    # (workouts.templates.session_name is the one place that decides).
    title = Column(String(30))
    # Where this session happens (training_places.py, 2026-12-28): a name from their list of places, or a few words for
    # a one-off place. Empty: their usual place, as every session was before. The latest one is where they are.
    place = Column(String(60))

    sets = relationship("SetLog", back_populates="session", order_by="SetLog.id",
                        cascade="all, delete-orphan")


class SetLog(Base):
    __tablename__ = "set_logs"

    id = Column(Integer, primary_key=True)
    session_id = Column(Integer, ForeignKey("workout_sessions.id"), nullable=False)
    exercise = Column(String(40), nullable=False)      # canonical slug
    exercise_label = Column(String(60))                # display
    set_index = Column(Integer, default=0)
    planned_weight = Column(Float)
    planned_reps = Column(Integer)
    actual_weight = Column(Float)
    actual_reps = Column(Integer)
    done = Column(Boolean, default=False)
    done_at = Column(DateTime)
    source = Column(String(10))                        # card | text | tapback | coach
    provider_message_ref = Column(String(120))         # per-exercise message id (tapback path)
    # What a set of this row is (workouts/kinds.py): load | reps | added | hold | dist. Empty on every row written
    # before 2026-12-27 and on anyone the build is off for: those read as they always did (weight x reps, or reps
    # alone when nothing was planned with a weight). weight and reps keep their meaning; a hold's time and an
    # interval's time are seconds, an interval's distance is metres.
    kind = Column(String(8))
    detail = Column(String(40))                        # shown small under the name ("20 mm edge"); display only
    planned_seconds = Column(Integer)
    actual_seconds = Column(Integer)
    planned_distance_m = Column(Float)
    actual_distance_m = Column(Float)
    # The rest the coach planned between sets of this exercise, in seconds: the same value on each of its sets, empty
    # when none was planned. The card counts it down (workouts.kinds.rest_of reads it for an exercise).
    rest_seconds = Column(Integer)
    # A warm-up set (workouts/warmups.py): on the card before the working sets, ticked like any set, and left out of
    # everything that measures the work (PRs, totals, set counts, last time, what the next card plans). Empty on
    # every row written before 2026-12-28 and on anyone the build is off for: a working set, as every set was.
    warmup = Column(Boolean)

    session = relationship("WorkoutSession", back_populates="sets")


class WeightLog(Base):
    __tablename__ = "weight_logs"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    weighed_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    weight_lbs = Column(Float, nullable=False)
    notes = Column(Text)  # optional context from user

    user = relationship("User", back_populates="weight_logs")


class DailyLog(Base):
    __tablename__ = "daily_logs"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    date = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    sleep_hours = Column(Float)
    energy_level = Column(Integer)  # 1-5
    daily_rating = Column(Integer)  # 1-5
    weight = Column(Float)
    meals = Column(JSON)  # {breakfast: {planned, adherence}, lunch: {...}, dinner: {...}}
    notes = Column(Text)
    workout_confirmed = Column(Boolean, default=False)  # True only when user explicitly confirmed training

    user = relationship("User", back_populates="daily_logs")


class DiningMenuItem(Base):
    __tablename__ = "dining_menu_items"

    id = Column(Integer, primary_key=True)
    scraped_date = Column(String(10), nullable=False)   # YYYY-MM-DD
    hall = Column(String(50), nullable=False)           # crossroads / foothill / clark_kerr / cafe3
    meal_period = Column(String(20), nullable=False)    # breakfast / lunch / dinner / brunch
    station = Column(String(100))
    item_name = Column(String(200), nullable=False)
    calories = Column(Integer)
    protein_g = Column(Float)
    carbs_g = Column(Float)
    fat_g = Column(Float)
    fiber_g = Column(Float)
    serving_size = Column(String(50))
    allergens = Column(Text)     # comma-separated: nuts, gluten, dairy...
    dietary_tags = Column(Text)  # comma-separated: vegan, vegetarian, halal
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class TokenUsage(Base):
    """
    One row per Anthropic messages.create() call. Persisted because Railway
    log retention can't support historical aggregation. Stores raw token
    buckets (so we can recompute) AND the as-charged cost_usd at insert time
    (so historical totals stay correct if MODEL_PRICING changes later).
    See plans/cued-memory-architecture-joyful-ullman.md — Phase C1.5.
    """
    __tablename__ = "token_usage"

    id = Column(Integer, primary_key=True)
    # ON DELETE SET NULL: when a user is deleted, the cost row survives
    # (it represents real spend that already happened) but its user_id
    # becomes NULL — treated as a "system call" thereafter. Without this,
    # admin user-delete fails with ForeignKeyViolation on Postgres.
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), index=True)
    model = Column(String(10))   # "sonnet" | "haiku"
    site = Column(String(60))    # e.g. "coach.get_coach_response", "extract_and_store_memory"
    input_tokens = Column(Integer, default=0)                  # fresh uncached input
    cache_creation_input_tokens = Column(Integer, default=0)
    cache_read_input_tokens = Column(Integer, default=0)
    output_tokens = Column(Integer, default=0)
    cost_usd = Column(Float, default=0.0)


class PollAttempt(Base):
    """Every send_poll call and what the gate said (inbound kinds step 8, 2026-11-18 watch:
    refusals only went to the web log, which deploys rotate away — "did it try and get
    blocked, or never try?" had no answer). Append-only; read by hand / the admin console."""
    __tablename__ = "poll_attempts"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    source = Column(String(20), nullable=False)          # coach | heartbeat | admin
    title = Column(String(200))
    topic = Column(String(80))
    ok = Column(Boolean, nullable=False)
    result = Column(Text)                                 # the exact 'ok: …' / 'error: …' line
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class ProcessedMessage(Base):
    """
    Webhook idempotency ledger — one row per Twilio MessageSid we have accepted
    for processing. The UNIQUE constraint on message_sid is the whole mechanism:
    a re-delivered inbound (Twilio retries webhooks it can't answer within ~15s,
    which a slow synchronous classify_message can trip) hits the constraint and
    is deduped instead of double-writing state. Append-only; kept off the hot
    `messages` table so it's independently revertable.

    Claimed at the top of the webhook (so concurrent retries dedupe) and RELEASED
    on an unhandled exception in the synchronous pass (so a crash-after-claim
    doesn't leave a poisoned claim that would silently drop Twilio's retry).
    """
    __tablename__ = "processed_messages"

    id = Column(Integer, primary_key=True)
    message_sid = Column(String(200), unique=True, nullable=False)   # 200: poll vote ids ≈ 120 chars
    # ON DELETE SET NULL so deleting a user never fails on this ledger (same
    # discipline as token_usage); the dedup row is not worth blocking a delete.
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    received_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class Event(Base):
    """
    Append-only episodic record: things that happened. Written synchronously on
    the inbound path by a deterministic regex floor for the two nudge-critical
    types (went_to_gym, in_class) — same pattern as the safety pre-pass. Read via
    events.todays_events(), which windows by the user's LOCAL day (a 5pm-Pacific
    gym visit is 1am-UTC-tomorrow, so a naive UTC window would mis-bucket it).

    Timestamps are stored as naive UTC (matching quiet_until / session_state).
    """
    __tablename__ = "events"
    # A synced calendar event is uniquely (user, source, external_id) — the upsert
    # key so a re-pull updates the row instead of duplicating it. Existing regex/model
    # events have external_id=NULL; Postgres treats NULLs as distinct, so they never
    # collide with each other or with this constraint.
    __table_args__ = (UniqueConstraint("user_id", "source", "external_id",
                                       name="uq_events_user_source_external"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    event_type = Column(String(30), nullable=False)  # went_to_gym | in_class | skipped | ate | traveling | life | scheduled
    occurred_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    ends_at = Column(DateTime, nullable=True)         # e.g. in_class end (naive UTC); None = use default duration
    source = Column(String(20), default="regex")      # regex | model | gcal | bcourses | canvas
    raw_text = Column(Text)                            # the message snippet that triggered detection
    title = Column(String(300))                        # display title (calendar events); regex/model use raw_text
    external_id = Column(String(512))                  # provider id: "<calendar_id>:<event_id>" for gcal; NULL otherwise
    guests = Column(Integer, default=None)             # other people on a calendar event (gcal sync); None = not known
    series_id = Column(String(512))                    # gcal recurringEventId (the master) for an instance of a repeating event; NULL otherwise
    all_day = Column(Boolean, default=False)           # a calendar all-day event (date, no time)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    deleted_at = Column(DateTime, default=None)        # soft delete — filter via models.active()
    edits = Column(JSON, default=None)                 # append-only manage_log edit audit


class Integration(Base):
    """One third-party OAuth connection per (user, provider). The shared home for
    Google Calendar, Strava, bCourses, and any later wearable. Tokens are stored
    as Fernet ciphertext (integrations.crypto) — NEVER plaintext, never logged,
    never in the coach's context. The coach sees only the derived status line
    (integrations.base.status_line), e.g. "gcal connected, strava connected".

    `meta` (JSONB) carries the provider-specific bits: per-calendar syncToken /
    feed_url / last_sync_at / last_error, and the pending single-use connect
    nonce during an in-flight OAuth handshake. Timestamps are naive UTC (matching
    events / session_state)."""
    __tablename__ = "integrations"
    # One row per (user, provider, account). `account` is "" for the primary connection
    # (every existing row; every caller that doesn't care). A SECOND Google account for the
    # same provider (school calendar on a different login, 2026-10-02) gets its own row with
    # account=<that account's external_id>; gcal_sync syncs every connected row.
    __table_args__ = (UniqueConstraint("user_id", "provider", "account", name="uq_integrations_user_provider_account"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    provider = Column(String(16), nullable=False)   # gcal | bcourses | strava | fitbit | whoop | oura
    account = Column(String(64), nullable=False, default="", server_default="")   # "" = primary
    status = Column(String(16), nullable=False, default="pending")  # pending | connected | revoked | error | archived (account_lifecycle; tokens kept for Restore, never synced)
    access_token = Column(Text)                      # Fernet ciphertext (nullable — bcourses has none)
    refresh_token = Column(Text)                     # Fernet ciphertext
    expires_at = Column(DateTime)                    # naive UTC; when the access token dies
    scopes = Column(Text)                            # granted scopes, space/comma-delimited
    external_id = Column(String(64))                 # provider's user/athlete id (Google sub, Strava athlete id)
    meta = Column(JSON, default=dict)                # sync tokens, feed urls, last_sync_at, last_error, connect nonce
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
                        onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class WearableDay(Base):
    """One row per (user, provider, LOCAL day) of daily wearable summaries — the Google
    Health API (Fitbit / Pixel Watch; integrations/google_health_sync.py) first, the same
    shape for any later device. Daily totals only (no intraday). Sleep is keyed by the
    morning it ENDS and only the main sleep counts; sleep_start/end are naive UTC like
    every other timestamp. Weight does NOT live here — scale readings go to
    weight_logs so the WEIGHT trend and adaptive targets see them unchanged."""
    __tablename__ = "wearable_days"
    __table_args__ = (UniqueConstraint("user_id", "provider", "day", name="uq_wearable_days_user_provider_day"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    provider = Column(String(16), nullable=False)      # google_health | (later: oura, whoop, garmin)
    day = Column(String(10), nullable=False)           # YYYY-MM-DD in the user's timezone
    steps = Column(Integer)
    calories_out = Column(Integer)                     # device's total burn estimate for the day
    active_minutes = Column(Integer)                   # very + fairly active
    resting_hr = Column(Integer)                       # bpm
    hrv_rmssd = Column(Float)                          # ms, nightly (main sleep)
    sleep_minutes = Column(Integer)                    # main sleep, minutes asleep
    sleep_start = Column(DateTime)                     # naive UTC
    sleep_end = Column(DateTime)                       # naive UTC
    sleep_efficiency = Column(Integer)                 # 0-100, asleep / time in the sleep period
    # Everything else the watch sends for the day (wearable_full.py): sleep stages and awake stretches, naps, breathing,
    # oxygen, skin temperature, zone minutes, distance and the rest. Written only with WEARABLE_FULL_ENABLED on for them.
    detail = Column(JSON)
    synced_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class HeartbeatTick(Base):
    """One row per heartbeat tick decision (spoke or silent + why). Fed back into
    the next tick's context so the coach can't re-conclude and re-send the same
    nudge three times (the anti-repetition signal, distinct from the daily cap)."""
    __tablename__ = "heartbeat_ticks"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    decided_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    spoke = Column(Boolean, default=False)
    reason = Column(Text)              # silence reason, or "spoke"
    message = Column(Text)             # the composed message when spoke
    # Addendum: the search DECISION, not just the outcome — was the tool offered
    # (under budget), did the model invoke it, and what it asked. The per-day search
    # budget derives from search_used over the user-local day (no counter to drift),
    # and the burn-in reads these to answer "searched because needed, or because
    # present?" two-track (searched vs unsearched cost + speak rate).
    search_available = Column(Boolean, default=False)
    search_used = Column(Boolean, default=False)
    search_query = Column(Text)
    # Stale-tick skip (stale_skip.py): the state fingerprint the NEXT tick compares
    # against; whether the skip rule would have skipped this tick (shadow audit —
    # stale_would_skip AND spoke == a false negative); and the model's own recheck
    # time from stay_silent(recheck_in_minutes), if it set one.
    fingerprint = Column(String(32))
    stale_would_skip = Column(Boolean, default=False)
    backoff_would_skip = Column(Boolean, default=False)   # dormant-user backoff verdict (shadow audit)
    recheck_at = Column(DateTime)
    # The cheap first-pass model's choice on this tick, in shadow (heartbeat._screen_verdict):
    # 'silent' | 'speak' | 'error', or NULL when it was not asked. Never read by the decision.
    screen_verdict = Column(String(12))


class CacheEvent(Base):
    """Evidence about the prompt cache that has to outlive a deploy (cache_keepalive.py): a site sending a
    different cached prefix than before (`prefix_changed`), and the forced looks at every held prefix around
    00:00 UTC (`probe`). Read by scripts/cache_midnight_report.py. No user, no message text."""
    __tablename__ = "cache_events"

    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), index=True)
    kind = Column(String(20))            # prefix_changed | probe
    site = Column(String(60))
    server_tools = Column(Boolean)       # the prefix carries a server tool (web search)
    read_tokens = Column(Integer)
    write_tokens = Column(Integer)
    detail = Column(String(200))


class SchedulerRun(Base):
    """When each long-interval job last STARTED (job_clock.py), so a new process resumes the job's clock
    instead of starting it from zero. One row per APScheduler job id."""
    __tablename__ = "scheduler_runs"

    job_id = Column(String(60), primary_key=True)
    last_started_at = Column(DateTime)


class ConsolidationRun(Base):
    """One row per nightly consolidation attempt per user. Home for the three
    audit guarantees: the JSON diff, the human-readable summary (founder's daily
    sanity check), and the pre-run profile snapshot for rollback. `aborted` marks
    a run the bounded-delta guardrail rejected (live memory left untouched)."""
    __tablename__ = "consolidation_runs"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    ran_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    valid_before = Column(Integer, default=0)      # count of valid (non-history) entries pre-run
    removed_count = Column(Integer, default=0)     # entries closed/merged out this run
    aborted = Column(Boolean, default=False)       # bounded-delta guardrail tripped -> nothing written
    summary = Column(Text)                         # one-line human-readable per-user change summary
    diff = Column(JSON)                            # structured before/after of touched entries
    prev_profile = Column(JSON)                    # pre-run user_profile_memory snapshot (rollback)


class EpisodicDigest(Base):
    """A short dated prose note of the non-obvious substance of a session —
    especially NON-fitness life context ("orgo midterm tomorrow", "moving out").
    The heartbeat's raw material for personal follow-ups. Kept OUT of
    user_profile_memory so nightly consolidation never dedupes/closes it. Distinct
    from the watermark summarizer (coaching decisions) and from Event (structured
    nudge detections). Soft-deletable — filter via models.active()."""
    __tablename__ = "episodic_digests"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    occurred_on = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    text = Column(Text, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    deleted_at = Column(DateTime, default=None)    # soft delete — filter via models.active()


def claim_message_sid(message_sid: str, user_id: int = None) -> bool:
    """
    Claim a Twilio MessageSid for idempotent processing.

    Returns True  -> PROCEED (newly claimed, OR fail-open on a missing sid /
                     unexpected error — a rare duplicate beats a dropped message).
    Returns False -> this sid was already processed; caller should stop (duplicate).

    Fail-open is deliberate: on a messaging rail, never let dedup bookkeeping drop
    a real message. Only a genuine UNIQUE violation returns False.
    """
    if not message_sid:
        return True
    session = get_session()
    try:
        session.add(ProcessedMessage(message_sid=message_sid, user_id=user_id))
        session.commit()
        return True
    except IntegrityError:
        session.rollback()
        return False
    except Exception as e:  # noqa: BLE001 — fail open on anything unexpected
        session.rollback()
        logger.warning("SID_CLAIM_FAILED sid=%s err=%s — failing open", message_sid, e)
        return True
    finally:
        session.close()


def release_message_sid(message_sid: str):
    """Release a claimed MessageSid (best-effort) so a crashed pass can be retried."""
    if not message_sid:
        return
    session = get_session()
    try:
        session.query(ProcessedMessage).filter(
            ProcessedMessage.message_sid == message_sid).delete()
        session.commit()
    except Exception as e:  # noqa: BLE001
        session.rollback()
        logger.warning("SID_RELEASE_FAILED sid=%s err=%s", message_sid, e)
    finally:
        session.close()


def get_or_create_today_log(session, user_id: int) -> "DailyLog":
    """Get today's DailyLog for a user, creating it if it doesn't exist."""
    from sqlalchemy import func
    from zoneinfo import ZoneInfo
    user = session.get(User, user_id)
    try:
        user_tz = ZoneInfo(user.user_timezone or "America/Los_Angeles") if user else ZoneInfo("America/Los_Angeles")
    except Exception:
        user_tz = ZoneInfo("America/Los_Angeles")
    # The user's LOCAL day as a naive-UTC window. `func.date(date) == local_today`
    # compared the UTC calendar date of the row against the user's local date, so
    # between 5pm and midnight Pacific every call created a fresh row and
    # confirm_workout_today / is_workout_confirmed_today disagreed (CI in UTC
    # caught it after 00:00Z; prod has the same hole every evening).
    from datetime import timedelta
    today = datetime.now(user_tz).date()
    lo = (datetime(today.year, today.month, today.day, tzinfo=user_tz)
          .astimezone(timezone.utc).replace(tzinfo=None))
    hi = lo + timedelta(days=1)
    log = (
        session.query(DailyLog)
        .filter(
            DailyLog.user_id == user_id,
            DailyLog.date >= lo,
            DailyLog.date < hi,
        )
        .order_by(DailyLog.id.asc())
        .first()
    )
    if not log:
        log = DailyLog(user_id=user_id,
                       date=datetime.now(timezone.utc).replace(tzinfo=None))
        session.add(log)
        session.commit()
    return log


def is_workout_confirmed_today(user_id: int) -> bool:
    """Return True if the user confirmed their workout today."""
    session = get_session()
    try:
        log = get_or_create_today_log(session, user_id)
        return bool(log.workout_confirmed)
    finally:
        session.close()


def confirm_workout_today(user_id: int):
    """Mark today's workout as confirmed for this user."""
    session = get_session()
    try:
        log = get_or_create_today_log(session, user_id)
        if not log.workout_confirmed:
            log.workout_confirmed = True
            session.commit()
    finally:
        session.close()


def maybe_infer_training_days(user_id: int) -> str | None:
    """
    Look at the last 3 weeks of DailyLog.workout_confirmed to infer
    which days of the week the user consistently trains.

    Consistency rules:
    - A day is included if it appears in at least 2 of the 3 weeks
      (allows one missed week without breaking the pattern)
    - At least 3 consistent days must qualify before writing anything
      (avoids locking in a half-formed schedule in the first two weeks)
    - Only runs when confirmed_training_days is not yet set

    Returns the locked-in day string (e.g. "mon,wed,fri") or None.
    Called in a background thread after each workout confirmation.
    """
    from datetime import timedelta
    from collections import defaultdict

    DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    WEEKS_REQUIRED = 3
    WEEKS_MATCH_THRESHOLD = 2   # day must appear in at least this many weeks
    MIN_DAYS_TO_LOCK = 3        # need at least this many consistent days total

    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user or user.confirmed_training_days:
            return None  # already locked in, nothing to do

        today = datetime.now(timezone.utc).date()
        cutoff = today - timedelta(weeks=WEEKS_REQUIRED)

        logs = (
            session.query(DailyLog)
            .filter(
                DailyLog.user_id == user_id,
                DailyLog.workout_confirmed == True,
                DailyLog.date >= cutoff,
            )
            .all()
        )

        if not logs:
            return None

        # Group confirmed days by ISO week number
        weeks: dict[int, set[int]] = defaultdict(set)
        for log in logs:
            log_date = log.date.date() if hasattr(log.date, "date") else log.date
            week_num = log_date.isocalendar()[1]
            weeks[week_num].add(log_date.weekday())  # 0=Mon … 6=Sun

        if len(weeks) < WEEKS_REQUIRED:
            return None

        # Count how many weeks each weekday appears in
        week_sets = list(weeks.values())
        day_counts: dict[int, int] = defaultdict(int)
        for week_set in week_sets:
            for day in week_set:
                day_counts[day] += 1

        # Keep days that appear in at least WEEKS_MATCH_THRESHOLD weeks
        consistent_days = {day for day, count in day_counts.items() if count >= WEEKS_MATCH_THRESHOLD}

        if len(consistent_days) < MIN_DAYS_TO_LOCK:
            return None

        day_str = ",".join(DAY_NAMES[d] for d in sorted(consistent_days))
        user.confirmed_training_days = day_str
        session.commit()
        return day_str

    finally:
        session.close()


ACTIVE_MEAL_WINDOW_SECONDS = 600  # 10 minutes


def set_active_meal(user_id: int, meal_id: int):
    """Mark a meal as the active meal being discussed."""
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user:
            user.active_meal_id = meal_id
            user.active_meal_updated_at = datetime.now(timezone.utc)
            session.commit()
    finally:
        session.close()


def get_active_meal(user_id: int):
    """
    Return the active Meal row if the context window is still open, else None.
    Also clears the context if the window has expired.
    """
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user or not user.active_meal_id or not user.active_meal_updated_at:
            return None

        elapsed = (datetime.now(timezone.utc) - user.active_meal_updated_at.replace(tzinfo=timezone.utc)).total_seconds()
        if elapsed > ACTIVE_MEAL_WINDOW_SECONDS:
            user.active_meal_id = None
            user.active_meal_updated_at = None
            session.commit()
            return None

        meal = session.get(Meal, user.active_meal_id)
        return meal
    finally:
        session.close()


def clear_active_meal(user_id: int):
    """Explicitly close the active meal context (topic change, etc.)."""
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user:
            user.active_meal_id = None
            user.active_meal_updated_at = None
            session.commit()
    finally:
        session.close()


def get_session_state(user_id: int) -> dict | None:
    """Return the user's current session state, or None if stale/unset."""
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user or not user.session_state:
            return None
        state = user.session_state
        started_at = state.get("started_at")
        if started_at:
            started = datetime.fromisoformat(started_at)
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            now = datetime.now(timezone.utc)
            # Auto-clear if from a previous calendar day (midnight reset)
            if started.date() < now.date():
                user.session_state = None
                session.commit()
                return None
            # Auto-clear stale gym sessions (2+ hours)
            if state.get("status") == "at_gym" and (now - started).total_seconds() > 7200:
                user.session_state = None
                session.commit()
                return None
        return state
    finally:
        session.close()


def set_session_state(user_id: int, status: str, **kwargs):
    """Set the user's session state."""
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user:
            state = {"status": status, "started_at": datetime.now(timezone.utc).isoformat()}
            state.update(kwargs)
            user.session_state = state
            session.commit()
    finally:
        session.close()


def clear_session_state(user_id: int):
    """Clear the user's session state."""
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user and user.session_state:
            user.session_state = None
            session.commit()
    finally:
        session.close()


def resolve_pending_clarification(user_id: int, answer: str):
    """
    If a clarification question is pending and unanswered, store the user's reply as the answer.
    Called on any incoming message — first reply after the question is asked gets captured.
    """
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return
        if user.pending_clarification_topic and not user.pending_clarification_answer:
            user.pending_clarification_answer = answer.strip()
            session.commit()
    finally:
        session.close()



def ensure_todays_totals(user_id: int):
    """
    Reset today's running totals if they're from a previous day.
    Should be called before reading or updating daily totals.
    Uses the user's timezone to determine 'today'.
    """
    from zoneinfo import ZoneInfo
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return

        try:
            user_tz = ZoneInfo(user.user_timezone or "America/Los_Angeles")
        except Exception:
            user_tz = ZoneInfo("America/Los_Angeles")

        today_str = datetime.now(user_tz).strftime("%Y-%m-%d")

        if user.totals_date != today_str:
            user.calories_today = 0
            user.protein_today = 0
            user.carbs_today = 0
            user.fat_today = 0
            user.totals_date = today_str
            session.commit()
    finally:
        session.close()


def active(session, Model, user_id=None):
    """Soft-delete CHOKEPOINT. Every reader of a soft-deletable table (Meal,
    Workout, Event) queries through this, so a future reader can't forget the
    deleted filter and resurrect ghost rows. Returns a Query to further filter/order."""
    q = session.query(Model).filter(Model.deleted_at.is_(None))
    if user_id is not None:
        q = q.filter(Model.user_id == user_id)
    return q


def recompute_daily_totals(user_id: int):
    """Recompute today's cal/protein/carb/fat from ACTIVE meals in the user's local
    day. The counters are denormalized (incremented per meal), so a soft-delete or
    edit must recompute from source — not just filter a query — or a deleted meal's
    macros linger in the totals (the correction round-trip depends on this)."""
    from zoneinfo import ZoneInfo
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return
        # ONE shared window (timefmt.local_day_bounds), so the cache and the prompt's
        # TODAY'S TOTALS block agree — including a user's custom day_reset_hour.
        from timefmt import local_day_bounds, resolve_tz
        start, end = local_day_bounds(user)
        meals = (active(session, Meal, user_id=user_id)
                 .filter(Meal.eaten_at >= start, Meal.eaten_at < end).all())
        user.calories_today = sum(m.calories or 0 for m in meals)
        user.protein_today = sum(m.protein_g or 0 for m in meals)
        user.carbs_today = sum(m.carbs_g or 0 for m in meals)
        user.fat_today = sum(m.fat_g or 0 for m in meals)
        # totals_date labels the window by the local date it STARTED (with a shifted
        # reset, a 1am meal belongs to the day that began the prior morning).
        user.totals_date = (start.replace(tzinfo=timezone.utc)
                            .astimezone(resolve_tz(user)).strftime("%Y-%m-%d"))
        session.commit()
    finally:
        session.close()


class ActivityDay(Base):
    """One row per (user, local day, signal): the presence events the retention page needs
    and `messages` can't give it — a workout-card open, a tapback, a stat-card view — plus
    the inbound text for a uniform read. Written by wake_model.touch_last_active (every
    caller already routes through it); users.last_active_at keeps only the LATEST stamp, so
    before this table a card-only day was unrecoverable. Read by admin_engagement."""
    __tablename__ = "activity_days"
    __table_args__ = (UniqueConstraint("user_id", "day", "signal", name="uq_activity_days_user_day_signal"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    day = Column(String(10), nullable=False)           # YYYY-MM-DD in the user's timezone
    signal = Column(String(16), nullable=False)        # inbound | tapback | card_open | stat_card_view
    first_at = Column(DateTime, nullable=False)        # naive UTC, first event of the day
    last_at = Column(DateTime, nullable=False)         # naive UTC, latest event of the day
    count = Column(Integer, default=1)


class TurnLatency(Base):
    """One row per answered turn: where the wall time went, from the first text's arrival to
    our reply leaving (founder 2026-12-13: reply time on the admin console). The same numbers
    as the TURN_LATENCY log line, which deploys rotate away. Written by turn_latency.record
    after the reply is sent; read by admin_insights."""
    __tablename__ = "turn_latencies"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), index=True)
    path = Column(String(20))          # model | onboarding | intake_loop
    messages = Column(Integer)         # texts folded into the turn
    wait_s = Column(Float)             # first text's arrival → buffer flush
    prelude_s = Column(Float)          # flush → model loop start
    loop_s = Column(Float)             # the model loop (context + model calls + tools)
    send_s = Column(Float)             # send_sms
    total_s = Column(Float)            # arrival → sent
    model_calls = Column(Integer)
    model_s = Column(Float)            # summed model call time inside the loop
    tool_s = Column(Float)             # summed tool time inside the loop


class OutreachDecision(Base):
    """One decision about a text Cued would start on its own (outreach.py): sent or not, and why. What was DECIDED,
    not only what was sent, so the same question is not put to the coach again and again."""
    __tablename__ = "outreach_decisions"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), index=True)
    kind = Column(String(40), nullable=False)
    sent = Column(Boolean, default=False)
    reason = Column(String(300))
    body = Column(Text)


class PersonPage(Base):
    """One page on a person, rewritten each night from their thread (person_page.py): who they are and how to act
    with them, what not to do, what we got wrong, which unasked texts are welcome, what is not known yet. The
    newest row is the page; older rows are kept to see how the read changes."""
    __tablename__ = "person_pages"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), index=True)
    body = Column(Text, nullable=False)
    words = Column(Integer)
    marks = Column(Integer)                 # how many (said …) / (inferred …) marks the page carries
    last_message_id = Column(Integer)       # the newest message it was written from


class MessageTranslation(Base):
    """The English of one text, for the founder to read on the admin person page ("Show in English",
    admin_translate.py). Written only when he clicks; never read by the coach or sent to anyone. One row per
    message; goes with the message (ON DELETE CASCADE). source_hash is the body it was made from, so a text the
    coach edited afterwards is translated again."""
    __tablename__ = "message_translations"

    message_id = Column(Integer, ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True)
    english = Column(Text)
    is_english = Column(Boolean, nullable=False, default=False)   # already English: nothing to show
    source_hash = Column(String(16))
    model = Column(String(60))
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class School(Base):
    """One school, shared by every student there (school_terms.py): its term dates, read once on its own .edu site.
    Keyed by that site's domain; aliases are every spelling students wrote that led here."""
    __tablename__ = "schools"

    id = Column(Integer, primary_key=True)
    domain = Column(String(120), unique=True, nullable=False)   # ucmerced.edu; 'unknown:<name>' while not found
    name = Column(String(120))
    aliases = Column(JSON, default=list)                       # school_terms.name_key of each spelling
    academic_calendar = Column(JSON, default=None)             # same shape as a place profile's academic_calendar
    source_url = Column(String(500))
    status = Column(String(20), default="ok")                  # ok | not_found
    note = Column(String(300))
    checked_at = Column(DateTime)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class TurnContext(Base):
    """What the coach saw on one reply turn (turn_context.py): the context block as it went to the model,
    zlib-compressed. Kept TURN_CONTEXT_KEEP_DAYS, so a real moment can be frozen exactly for the release check."""
    __tablename__ = "turn_contexts"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), index=True)
    kind = Column(String(20), default="reply")
    message_id = Column(String(120))
    incoming = Column(Text)
    chars = Column(Integer)
    context = Column(LargeBinary, nullable=False)
    # What the coach DID on the turn (turn_context.finish): every tool call of every model call with its
    # input, and the reply, zlib-compressed JSON. NULL until the turn finishes (or when it never did).
    actions = Column(LargeBinary)


class Reminder(Base):
    """An explicit "remind me" the coach promised. fire_at is naive UTC, code-computed
    from local_time in the user's timezone; recurring rows (recur_days 'tue,thu') re-arm
    after each send, one-offs deactivate. See reminders.py."""
    __tablename__ = "reminders"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    text = Column(String(300), nullable=False)
    local_time = Column(String(5), nullable=False)       # 'HH:MM' local
    recur_days = Column(String(30), default=None)        # 'tue,thu' | None (one-off)
    fire_at = Column(DateTime, nullable=False, index=True)
    source = Column(String(20), default="model")         # model | onboarding | admin
    active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    last_sent_at = Column(DateTime, default=None)
    sent_count = Column(Integer, default=0)
    cancelled_at = Column(DateTime, default=None)
    # Interval recurrence (water): every N hours between window_start and window_end
    # ('HH:MM' local; null = the user's wake/sleep, resolved at fire time), every day.
    every_hours = Column(Integer, default=None)
    window_start = Column(String(5), default=None)
    window_end = Column(String(5), default=None)
    # On hold because the reason it was set is over (reminder_season.py): why, and when it comes back (None = when they ask).
    held_reason = Column(String(160))
    held_until = Column(DateTime)
    deferred_since = Column(DateTime, default=None)   # first gate of the CURRENT slide; cleared on send (reminders._interval_gate max-defer)
    # Tied to something they do, not only the clock (reminders.follow_logged): 'meal' | 'workout'. It goes
    # follow_delay_min after one is logged from follows_from ('HH:MM' local) on; local_time is the time it goes on a
    # day nothing is logged. followed_at: when the one it last moved for happened (naive UTC).
    follows = Column(String(10), default=None)
    follow_delay_min = Column(Integer, default=None)
    follows_from = Column(String(5), default=None)
    followed_at = Column(DateTime, default=None)


class HeldOutbound(Base):
    """A coach message parked on an opted-in user's iMessage line while Photon is
    down (2026-09-28: "one number" — never hop to Twilio for someone who is on
    their line). The drain job (held_outbound.drain) re-tries in id order per user
    and delivers once Photon answers again; `message_ids` are the 'held' Message
    rows written at hold time (the conversation window sees them), flipped to
    'sent' + provider ids on delivery, or 'failed' if the hold expires. Timestamps
    are naive UTC. Auto-surfaced by the admin console's table browser."""
    __tablename__ = "held_outbound"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    phone = Column(String(20), nullable=False)
    body = Column(Text, nullable=False)                       # the full coach message (pre-split)
    message_type = Column(String(30), default="freeform")
    reply_to_sid = Column(String(200), default=None)          # threaded-reply target, if any (poll vote ids ≈ 120)
    status = Column(String(12), default="held", index=True)   # held | sending | sent | expired
    attempts = Column(Integer, default=0)
    last_error = Column(String(300), default=None)
    message_ids = Column(JSON, default=list)                  # 'held' Message row ids, bubble order
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    next_attempt_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), index=True)
    expires_at = Column(DateTime, nullable=False)
    sent_at = Column(DateTime, default=None)


class AgentTask(Base):
    """A deferred piece of work the coach promised ("i'll find the midterm room and text
    you"): goal + kind (lookup | watch), run_at computed in code (naive UTC), a bounded
    read-only tool run on a 60s sweep, one outbound on completion. See agent_tasks.py."""
    __tablename__ = "agent_tasks"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    goal = Column(String(300), nullable=False)
    kind = Column(String(10), default="lookup")          # lookup | watch
    run_at = Column(DateTime, nullable=False, index=True)
    every_minutes = Column(Integer, default=None)        # watch cadence
    until = Column(DateTime, default=None)               # watch end (naive UTC)
    status = Column(String(12), default="pending")       # pending | running | done | cancelled | failed
    source = Column(String(20), default="model")
    runs = Column(Integer, default=0)
    last_run_at = Column(DateTime, default=None)
    finished_at = Column(DateTime, default=None)
    result = Column(Text)                                # the sent text / failure note
    watch_last = Column(Text)                            # last observation (watch) / source fingerprint (routine)
    # routine (recurring check of a source on file — sources.py / agent_tasks.run_routine):
    source_url = Column(String(300), default=None)
    at_local = Column(String(5), default=None)           # "HH:MM" local run time
    weekday = Column(Integer, default=None)              # 0=Mon … 6=Sun for a weekly routine; None = daily
    cycle_at = Column(DateTime, default=None)            # when the current cycle was due (retries hang off it)
    # kind "computer" (computer.py): {brief, phase queued|working|collected, session_id, started_at, report, files, why}
    computer = Column(JSON, default=None)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class ComputerFile(Base):
    """A file the coach's computer made for them (computer.py): a spreadsheet, a PDF, a screenshot. Reached by
    `token` (random, unguessable), never by user id. Deleted after COMPUTER_FILE_TTL_DAYS."""
    __tablename__ = "computer_files"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    task_id = Column(Integer, ForeignKey("agent_tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    token = Column(String(40), nullable=False, unique=True, index=True)
    filename = Column(String(120), nullable=False)
    mime = Column(String(80), nullable=False)
    size = Column(Integer, nullable=False)
    data = Column(LargeBinary, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    opens = Column(Integer, default=0)


class Handoff(Base):
    """Something the coach handed them outside the thread (handoffs.py): a page, an email draft, a calendar event.
    Reached by `token` (random, unguessable), never by user id. payload is what the coach wrote."""
    __tablename__ = "handoffs"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    token = Column(String(40), nullable=False, unique=True, index=True)
    kind = Column(String(8), nullable=False)             # page | email | event
    title = Column(String(160), nullable=False)
    payload = Column(JSON, default=None)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    opened_at = Column(DateTime, default=None)           # first time the link was opened
    opens = Column(Integer, default=0)


class Commitment(Base):
    """Something they said they'd do, or something the coach said it would come back to (commitments.py).
    who: user | coach. next_check_at is when the sweep next acts on it (None = parked: waiting on their
    answer, or code has stopped following up); due_at is what was actually said."""
    __tablename__ = "commitments"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    who = Column(String(8), nullable=False)
    what = Column(String(200), nullable=False)
    due_at = Column(DateTime, default=None)
    next_check_at = Column(DateTime, default=None, index=True)
    status = Column(String(10), default="open")          # open | done | dropped
    outcome = Column(String(300), default=None)
    source = Column(String(20), default="model")
    follow_ups = Column(Integer, default=0)
    attempts = Column(Integer, default=0)
    light = Column(Boolean, default=False)               # put off once because the last follow-up went unanswered
    last_follow_up_at = Column(DateTime, default=None)
    opened_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    closed_at = Column(DateTime, default=None)


class TeamMember(Base):
    """A teammate's login for the team dashboard (/team, team_auth.py): numbers only, no texts and
    nothing that reaches a person. The founder adds one from /admin/team and passes on a
    one-time link; the teammate sets their own password there. Only hashes are stored: the
    password (werkzeug pbkdf2) and the unused invite link (sha256 of its token)."""
    __tablename__ = "team_members"

    id = Column(Integer, primary_key=True)
    email = Column(String(200), unique=True, nullable=False)   # lowercased; the login name
    name = Column(String(100), nullable=False)
    password_hash = Column(Text, default=None)                # None until the invite link is used
    invite_token_hash = Column(String(64), default=None, index=True)
    invite_expires_at = Column(DateTime, default=None)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    last_login_at = Column(DateTime, default=None)
    disabled_at = Column(DateTime, default=None)              # access removed; the row stays for the record


class TeamSession(Base):
    """One signed-in browser of a TeamMember. The cookie holds a random token and this row its
    sha256, so removing someone's access (or their signing out) ends the session on the server
    and nothing depends on FLASK_SECRET_KEY."""
    __tablename__ = "team_sessions"

    id = Column(Integer, primary_key=True)
    member_id = Column(Integer, ForeignKey("team_members.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash = Column(String(64), unique=True, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    last_seen_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    expires_at = Column(DateTime, nullable=False)


def init_db():
    """Create all tables."""
    Base.metadata.create_all(engine)


def get_session():
    """Get a new database session."""
    return Session()


if __name__ == "__main__":
    init_db()
    print("Database initialized.")