"""Google Health API provider (Part 2a) — Fitbit / Fitbit Air / Pixel Watch, read-only.

The legacy Fitbit Web API is turned down on 2026-09-30 (dev.fitbit.com carries the
notice); the Google Health API is its successor. Verified against
developers.google.com/health on 2026-09-24:

  auth      the normal Google OAuth 2.0 endpoints, so this reuses the gcal client
            (GOOGLE_OAUTH_CLIENT_ID / SECRET) — the Health API just has to be enabled on
            that Cloud project and its scopes added on the consent screen.
  scopes    googlehealth.activity_and_fitness.readonly (steps, calories, AZM)
            googlehealth.health_metrics_and_measurements.readonly (resting HR, HRV, weight)
            googlehealth.sleep.readonly
            All three are RESTRICTED scopes: fine in Testing mode for listed test users
            (≤100), OAuth verification + CASA before a public launch.
  base      https://health.googleapis.com/v4 ; users/me = the token's owner
  reads     dataPoints:dailyRollUp for interval types (steps / total-calories /
            active-zone-minutes; end date EXCLUSIVE, total-calories max 14 days),
            dataPoints (list) with a date filter for the daily types
            (daily-resting-heart-rate / daily-heart-rate-variability) and weight,
            dataPoints:reconcile for sleep sessions (type MAIN_SLEEP vs NAP).
  identity  GET users/me/identity → healthUserId (the webhook payload's user key).

DO NOT pass include_granted_scopes=true here: if the user ever consented to legacy
fitness.* scopes on this client they get unioned into the token and Health calls 403.
The sync ORCHESTRATION lives in google_health_sync.py, not here.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta, date
from urllib.parse import urlencode

import requests

import config
from integrations import base
from integrations.base import Provider, TokenBundle

logger = logging.getLogger("cued.integrations.google_health")

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://health.googleapis.com/v4"
SCOPE = ("https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly "
         "https://www.googleapis.com/auth/googlehealth.health_metrics_and_measurements.readonly "
         "https://www.googleapis.com/auth/googlehealth.sleep.readonly")
ALL_SOURCES = "users/me/dataSourceFamilies/all-sources"
WEARABLES = "users/me/dataSourceFamilies/google-wearables"
ROLLUP_MAX_DAYS = {"total-calories": 14, "heart-rate": 14, "active-minutes": 14,   # the documented 14-day caps;
                   "calories-in-heart-rate-zone": 14}                             # others 90


def _timeout() -> int:
    return getattr(config, "INTEGRATIONS_HTTP_TIMEOUT_S", 15)


def _expires_at(expires_in) -> datetime | None:
    try:
        return (datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


class GoogleHealthProvider(Provider):
    name = "google_health"
    label = "fitbit"           # the word users say; covers Fitbit Air / Pixel Watch too
    scopes = SCOPE

    def enabled(self) -> bool:
        return bool(config.GOOGLE_HEALTH_ENABLED)

    def authorize_url(self, *, state: str, redirect_uri: str) -> str:
        params = {
            "client_id": config.GOOGLE_OAUTH_CLIENT_ID,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": self.scopes,
            "access_type": "offline",   # refresh token
            "prompt": "consent",        # …every time, even on re-connect
            "state": state,
            # deliberately NO include_granted_scopes (see module docstring)
        }
        return f"{AUTH_URL}?{urlencode(params)}"

    def exchange_code(self, code: str, *, redirect_uri: str) -> TokenBundle:
        resp = requests.post(TOKEN_URL, data={
            "code": code,
            "client_id": config.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": config.GOOGLE_OAUTH_CLIENT_SECRET,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }, timeout=_timeout())
        resp.raise_for_status()
        tok = resp.json()
        return TokenBundle(
            access_token=tok.get("access_token"),
            refresh_token=tok.get("refresh_token"),
            expires_at=_expires_at(tok.get("expires_in")),
            scopes=tok.get("scope") or self.scopes,
            external_id=self._health_user_id(tok.get("access_token")),
        )

    def refresh(self, refresh_token: str) -> TokenBundle:
        resp = requests.post(TOKEN_URL, data={
            "client_id": config.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": config.GOOGLE_OAUTH_CLIENT_SECRET,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }, timeout=_timeout())
        resp.raise_for_status()
        tok = resp.json()
        # Google does NOT rotate refresh tokens — None here keeps the stored one.
        return TokenBundle(
            access_token=tok.get("access_token"),
            refresh_token=tok.get("refresh_token"),
            expires_at=_expires_at(tok.get("expires_in")),
            scopes=tok.get("scope"),
        )

    def _health_user_id(self, access_token: str | None) -> str | None:
        if not access_token:
            return None
        try:
            return get_identity(access_token).get("healthUserId") or None
        except Exception:
            logger.warning("GOOGLE_HEALTH_IDENTITY_FAILED", exc_info=True)
            return None

    def connected_message(self, integ) -> str:
        return "Connected. I'll see your sleep, steps and heart rate from here — no need to tell me"

    def sync_now(self, user_id: int):
        """First backfill right after connect, so the next reply already has last night."""
        from integrations import google_health_sync
        return google_health_sync.sync_user(user_id, days=config.GOOGLE_HEALTH_BACKFILL_DAYS)


# ─── Health API client (read) — used by google_health_sync ───────────────────

class HealthAPIError(RuntimeError):
    def __init__(self, status: int, path: str, body: str = ""):
        super().__init__(f"google health {status} on {path}: {body[:160]}")
        self.status = status
        self.path = path


def _headers(access_token: str) -> dict:
    return {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}


def _get(access_token: str, path: str, *, params: dict | None = None) -> dict:
    r = requests.get(f"{API}{path}", headers=_headers(access_token), params=params, timeout=_timeout())
    if r.status_code >= 400:
        raise HealthAPIError(r.status_code, path, r.text or "")
    return r.json() if r.text else {}


def _post(access_token: str, path: str, body: dict) -> dict:
    r = requests.post(f"{API}{path}", headers=_headers(access_token), json=body, timeout=_timeout())
    if r.status_code >= 400:
        raise HealthAPIError(r.status_code, path, r.text or "")
    return r.json() if r.text else {}


def _ymd(d: date) -> dict:
    return {"year": d.year, "month": d.month, "day": d.day}


def _date_of(node) -> str | None:
    """{year,month,day} (or {date:{...}}) → 'YYYY-MM-DD'."""
    if not isinstance(node, dict):
        return None
    d = node.get("date") if "date" in node and isinstance(node.get("date"), dict) else node
    try:
        return date(int(d["year"]), int(d["month"]), int(d["day"])).isoformat()
    except (KeyError, TypeError, ValueError):
        return None


def _num(v, cast=float):
    """Health API int64s arrive as strings ("8430"); tolerate both."""
    try:
        return cast(float(v))
    except (TypeError, ValueError):
        return None


def get_identity(access_token: str) -> dict:
    return _get(access_token, "/users/me/identity")


def daily_rollup(access_token: str, data_type: str, start: date, end_inclusive: date) -> list[dict]:
    """dataPoints:dailyRollUp, one civil day per window. The API's `end` is EXCLUSIVE
    (start Jul 28 / end Jul 30 → Jul 28 + Jul 29), so pass the inclusive end and we add a
    day. pageSize must not exceed the type's max duration (windowSizeDays × pageSize)."""
    days = (end_inclusive - start).days + 1
    cap = ROLLUP_MAX_DAYS.get(data_type, 90)
    if days > cap:
        start = end_inclusive - timedelta(days=cap - 1)
        days = cap
    body = {
        "range": {"start": {"date": _ymd(start)}, "end": {"date": _ymd(end_inclusive + timedelta(days=1))}},
        "windowSizeDays": 1,
        "pageSize": days,
        "dataSourceFamily": ALL_SOURCES,
    }
    resp = _post(access_token, f"/users/me/dataTypes/{data_type}/dataPoints:dailyRollUp", body)
    return list(resp.get("rollupDataPoints") or [])


def get_steps_by_day(access_token: str, start: date, end: date) -> dict[str, int]:
    out = {}
    for p in daily_rollup(access_token, "steps", start, end):
        d = _date_of(p.get("civilStartTime"))
        n = _num((p.get("steps") or {}).get("countSum"), int)
        if d and n is not None:
            out[d] = n
    return out


def get_calories_by_day(access_token: str, start: date, end: date) -> dict[str, int]:
    out = {}
    for p in daily_rollup(access_token, "total-calories", start, end):
        d = _date_of(p.get("civilStartTime"))
        n = _num((p.get("totalCalories") or {}).get("kcalSum"), int)
        if d and n:
            out[d] = n
    return out


def get_active_zone_minutes_by_day(access_token: str, start: date, end: date) -> dict[str, int]:
    """Fat-burn + cardio + peak minutes per day (Fitbit's Active Zone Minutes)."""
    out = {}
    for p in daily_rollup(access_token, "active-zone-minutes", start, end):
        d = _date_of(p.get("civilStartTime"))
        v = p.get("activeZoneMinutes") or {}
        total = sum(_num(v.get(k), int) or 0 for k in
                    ("sumInFatBurnHeartZone", "sumInCardioHeartZone", "sumInPeakHeartZone"))
        if d:
            out[d] = total
    return out


def _list_all(access_token: str, path: str, params: dict) -> list[dict]:
    out, token = [], None
    while True:
        p = dict(params)
        if token:
            p["pageToken"] = token
        body = _get(access_token, path, params=p)
        out.extend(body.get("dataPoints") or [])
        token = body.get("nextPageToken")
        if not token:
            return out


def get_resting_hr_by_day(access_token: str, start: date, end: date) -> dict[str, int]:
    pts = _list_all(access_token, "/users/me/dataTypes/daily-resting-heart-rate/dataPoints",
                    {"filter": f'daily_resting_heart_rate.date >= "{start.isoformat()}"'})
    out = {}
    for dp in pts:
        v = dp.get("dailyRestingHeartRate") or {}
        d = _date_of(v.get("date"))
        bpm = _num(v.get("beatsPerMinute"), int)
        if d and bpm and start.isoformat() <= d <= end.isoformat():
            out[d] = bpm
    return out


def get_hrv_by_day(access_token: str, start: date, end: date) -> dict[str, float]:
    pts = _list_all(access_token, "/users/me/dataTypes/daily-heart-rate-variability/dataPoints",
                    {"filter": f'daily_heart_rate_variability.date >= "{start.isoformat()}"'})
    out = {}
    for dp in pts:
        v = dp.get("dailyHeartRateVariability") or {}
        d = _date_of(v.get("date"))
        ms = _num(v.get("averageHeartRateVariabilityMilliseconds"))
        if d and ms and start.isoformat() <= d <= end.isoformat():
            out[d] = ms
    return out


def get_sleep_sessions(access_token: str, start: date) -> list[dict]:
    """Reconciled sleep sessions ending on/after `start` (civil). Each: {interval:{startTime,
    endTime,startUtcOffset,endUtcOffset}, type: STAGES|CLASSIC, metadata:{mainSleep|nap}, summary:{minutesAsleep,…}}.
    A page holds at most 25 sessions (the sleep guide), so a long window with naps goes on to the next page."""
    pts = _list_all(access_token, "/users/me/dataTypes/sleep/dataPoints:reconcile",
                    {"dataSourceFamily": WEARABLES,
                     "filter": f'sleep.interval.civil_end_time >= "{start.isoformat()}"'})
    return [dp.get("sleep") | {"name": dp.get("name")} for dp in pts if dp.get("sleep")]


AWAKE_STRETCH_MIN = 5          # an awake stage this long or longer is a stretch the coach is told about


def _mins_between(a: str | None, b: str | None) -> int:
    try:
        sa = datetime.fromisoformat(a.replace("Z", "+00:00"))
        sb = datetime.fromisoformat(b.replace("Z", "+00:00"))
        return max(0, int(round((sb - sa).total_seconds() / 60)))
    except (AttributeError, TypeError, ValueError):
        return 0


def sleep_detail(s: dict) -> dict:
    """Everything one reconciled sleep session says, as plain numbers, from the record the sleep call already
    returns (no extra call). Live shape (2026-12-29): summary.{minutesInSleepPeriod,
    minutesAsleep, minutesAwake, minutesToFallAsleep, minutesAfterWakeUp, stagesSummary[{type, minutes, count}]},
    stages[{startTime, endTime, type: AWAKE|LIGHT|DEEP|REM}], shortAwakenings[{startTime, endTime, type}].
    A CLASSIC night (no stages) has ASLEEP / RESTLESS / AWAKE in stagesSummary instead; those go through as named.
    Times stay RFC3339 UTC; the reader turns them into the person's clock."""
    summ = s.get("summary") or {}
    out: dict = {"tracked": s.get("type")}
    for key, field in (("in_bed", "minutesInSleepPeriod"), ("asleep", "minutesAsleep"), ("awake", "minutesAwake"),
                       ("to_fall_asleep", "minutesToFallAsleep"), ("after_wake", "minutesAfterWakeUp")):
        n = _num(summ.get(field), int)
        if n is not None:
            out[key] = n
    stages: dict = {}
    for st in summ.get("stagesSummary") or []:          # it can arrive twice over (spec, 2026-09-24): keep one per type
        t = str(st.get("type") or "").lower()
        if t and t not in stages:
            stages[t] = {"min": _num(st.get("minutes"), int) or 0, "count": _num(st.get("count"), int) or 0}
    if stages:
        out["stages"] = stages
    stretches = [[st.get("startTime"), st.get("endTime"), _mins_between(st.get("startTime"), st.get("endTime"))]
                 for st in (s.get("stages") or []) if st.get("type") == "AWAKE"]
    stretches = [x for x in stretches if x[2] >= AWAKE_STRETCH_MIN]
    if stretches:
        out["awake_stretches"] = stretches
    first = {}
    for st in s.get("stages") or []:
        t = st.get("type")
        if t in ("DEEP", "REM") and t.lower() not in first:
            first[t.lower()] = _mins_between((s.get("interval") or {}).get("startTime"), st.get("startTime"))
    if first:
        out["first_after"] = first                       # minutes from lying down to the first deep / REM stage
    short = s.get("shortAwakenings")
    if isinstance(short, list):
        out["short_wakes"] = len(short)
    return out


# ── everything else the API gives under the three scopes (wearable_full.py) ─────────────────────────────────────
# Shapes below were read off a live account (Fitbit Air) on 2026-12-29, not only the reference pages.
# Each reader returns {local date: plain numbers}; a type the device does not record comes back empty, not an error.

def _secs(v) -> int | None:
    """'3600s' → 3600."""
    try:
        return int(float(str(v).rstrip("s")))
    except (TypeError, ValueError):
        return None


def _in_window(d: str | None, start: date, end: date) -> bool:
    return bool(d) and start.isoformat() <= d <= end.isoformat()


def daily_points(access_token: str, data_type: str, key: str, start: date, end: date) -> dict[str, dict]:
    """A once-a-day type (daily-respiratory-rate, daily-oxygen-saturation, …) as {date: its payload}."""
    field = data_type.replace("-", "_")
    pts = _list_all(access_token, f"/users/me/dataTypes/{data_type}/dataPoints",
                    {"filter": f'{field}.date >= "{start.isoformat()}"'})
    out = {}
    for dp in pts:
        v = dp.get(key) or {}
        d = _date_of(v.get("date"))
        if _in_window(d, start, end):
            out[d] = v
    return out


def _r1(v):
    n = _num(v)
    return round(n, 1) if n is not None else None


def get_hrv_detail_by_day(access_token: str, start: date, end: date) -> dict[str, dict]:
    """The nightly HRV record whole: the average (what hrv_rmssd keeps), deep-sleep HRV, the heart rate outside REM."""
    out = {}
    for d, v in daily_points(access_token, "daily-heart-rate-variability", "dailyHeartRateVariability", start, end).items():
        row = {"avg": _r1(v.get("averageHeartRateVariabilityMilliseconds")),
               "deep": _r1(v.get("deepSleepRootMeanSquareOfSuccessiveDifferencesMilliseconds")),
               "non_rem_hr": _num(v.get("nonRemHeartRateBeatsPerMinute"), int),
               "entropy": _r1(v.get("entropy"))}
        out[d] = {k: x for k, x in row.items() if x is not None}
    return out


def get_breathing_by_day(access_token: str, start: date, end: date) -> dict[str, float]:
    out = {}
    for d, v in daily_points(access_token, "daily-respiratory-rate", "dailyRespiratoryRate", start, end).items():
        n = _r1(v.get("breathsPerMinute"))
        if n:
            out[d] = n
    return out


def get_breathing_by_stage(access_token: str, start: date, end: date) -> dict[str, dict]:
    """Breaths a minute in each sleep stage, keyed by the morning the sleep ended."""
    since = datetime(start.year, start.month, start.day, tzinfo=timezone.utc) - timedelta(days=1)
    pts = _list_all(access_token, "/users/me/dataTypes/respiratory-rate-sleep-summary/dataPoints",
                    {"filter": f'respiratory_rate_sleep_summary.sample_time.physical_time >= "{since.strftime("%Y-%m-%dT%H:%M:%SZ")}"'})
    out = {}
    for dp in pts:
        v = dp.get("respiratoryRateSleepSummary") or {}
        d = _date_of(((v.get("sampleTime") or {}).get("civilTime") or {}).get("date"))
        if not _in_window(d, start, end):
            continue
        row = {}
        for stage, k in (("deep", "deepSleepStats"), ("light", "lightSleepStats"), ("rem", "remSleepStats"),
                         ("all", "fullSleepStats")):
            n = _r1((v.get(k) or {}).get("breathsPerMinute"))
            if n:
                row[stage] = n
        if row:
            out[d] = row
    return out


def get_oxygen_by_day(access_token: str, start: date, end: date) -> dict[str, dict]:
    out = {}
    for d, v in daily_points(access_token, "daily-oxygen-saturation", "dailyOxygenSaturation", start, end).items():
        row = {"avg": _r1(v.get("averagePercentage")), "low": _r1(v.get("lowerBoundPercentage")),
               "high": _r1(v.get("upperBoundPercentage"))}
        row = {k: x for k, x in row.items() if x is not None}
        if row.get("avg"):
            out[d] = row
    return out


def get_skin_temp_by_day(access_token: str, start: date, end: date) -> dict[str, dict]:
    """The night's skin temperature against the person's own baseline, in °C (what the Fitbit app shows as +/-)."""
    out = {}
    for d, v in daily_points(access_token, "daily-sleep-temperature-derivations", "dailySleepTemperatureDerivations",
                             start, end).items():
        night, base = _num(v.get("nightlyTemperatureCelsius")), _num(v.get("baselineTemperatureCelsius"))
        if night is None or base is None:
            continue
        row = {"vs_usual": round(night - base, 2)}
        sd = _num(v.get("relativeNightlyStddev30dCelsius"))
        if sd is not None:
            row["usual_spread"] = round(sd, 2)
        out[d] = row
    return out


def get_vo2_by_day(access_token: str, start: date, end: date) -> dict[str, dict]:
    out = {}
    for d, v in daily_points(access_token, "daily-vo2-max", "dailyVo2Max", start, end).items():
        n = _r1(v.get("vo2Max"))
        if n:
            out[d] = {"vo2max": n, **({"level": v["cardioFitnessLevel"]} if v.get("cardioFitnessLevel") else {})}
    return out


def get_hr_zones_by_day(access_token: str, start: date, end: date) -> dict[str, list]:
    """Their heart-rate zones as the watch sets them: [[light, low bpm, high bpm], [moderate, …], …]."""
    out = {}
    for d, v in daily_points(access_token, "daily-heart-rate-zones", "dailyHeartRateZones", start, end).items():
        zones = [[str(z.get("heartRateZoneType") or "").lower(), _num(z.get("minBeatsPerMinute"), int),
                  _num(z.get("maxBeatsPerMinute"), int)] for z in v.get("heartRateZones") or []]
        if zones:
            out[d] = zones
    return out


def _rollup_by_day(access_token, data_type, start, end, pick) -> dict:
    out = {}
    for p in daily_rollup(access_token, data_type, start, end):
        d = _date_of(p.get("civilStartTime"))
        v = pick(p)
        if d and v not in (None, {}, []):
            out[d] = v
    return out


def get_day_rollups(access_token: str, start: date, end: date) -> dict[str, dict]:
    """Every daily total the API rolls up, as {date: {name: value}}: distance, floors, climb, active minutes by level,
    sitting time, active calories, the day's heart rate low / average / high, time in each heart-rate zone, and Active
    Zone Minutes by zone. Each type is asked for on its own, so one the device does not record (floors on a Fitbit
    Air) or one that fails leaves the rest in place."""
    def lvl(p):
        rows = (p.get("activeMinutes") or {}).get("activeMinutesRollupByActivityLevel") or []
        return {str(r.get("activityLevel")).lower(): _num(r.get("activeMinutesSum"), int) or 0 for r in rows}

    def zones(p):
        rows = (p.get("timeInHeartRateZone") or {}).get("timeInHeartRateZones") or []
        return {str(r.get("heartRateZone")).lower(): (_secs(r.get("duration")) or 0) // 60 for r in rows}

    def hr(p):
        v = p.get("heartRate") or {}
        row = {"low": _num(v.get("beatsPerMinuteMin"), int), "avg": _num(v.get("beatsPerMinuteAvg"), int),
               "high": _num(v.get("beatsPerMinuteMax"), int)}
        return {k: x for k, x in row.items() if x is not None}

    def azm(p):
        v = p.get("activeZoneMinutes") or {}
        return {"fat_burn": _num(v.get("sumInFatBurnHeartZone"), int) or 0,
                "cardio": _num(v.get("sumInCardioHeartZone"), int) or 0,
                "peak": _num(v.get("sumInPeakHeartZone"), int) or 0} if v else None

    def mm_km(p, key, field):
        n = _num((p.get(key) or {}).get(field))
        return round(n / 1_000_000, 2) if n else None

    picks = {
        "distance_km": ("distance", lambda p: mm_km(p, "distance", "millimetersSum")),
        "floors": ("floors", lambda p: _num((p.get("floors") or {}).get("countSum"), int)),
        "climb_m": ("altitude", lambda p: (lambda n: round(n / 1000) if n else None)(
            _num((p.get("altitude") or {}).get("gainMillimetersSum")))),
        "active_min": ("active-minutes", lvl),
        "sitting_min": ("sedentary-period", lambda p: (lambda s: s // 60 if s else None)(
            _secs((p.get("sedentaryPeriod") or {}).get("durationSum")))),
        "active_cal": ("active-energy-burned", lambda p: _num((p.get("activeEnergyBurned") or {}).get("kcalSum"), int)),
        "hr": ("heart-rate", hr),
        "hr_zone_min": ("time-in-heart-rate-zone", zones),
        "azm": ("active-zone-minutes", azm),
    }
    out: dict[str, dict] = {}
    for name, (data_type, pick) in picks.items():
        try:
            for d, v in _rollup_by_day(access_token, data_type, start, end, pick).items():
                out.setdefault(d, {})[name] = v
        except HealthAPIError as e:
            if e.status == 401:
                raise
            logger.info("GOOGLE_HEALTH_ROLLUP_SKIPPED type=%s status=%s", data_type, e.status)
    return out


def get_workouts_by_day(access_token: str, start: date, end: date) -> dict[str, list]:
    """Sessions the watch recorded (a walk it noticed, a run they started), keyed by the local day they began.
    Filter on civil_start_time: the end-time members are refused (400, live 2026-12-29)."""
    pts = _list_all(access_token, "/users/me/dataTypes/exercise/dataPoints",
                    {"filter": f'exercise.interval.civil_start_time >= "{start.isoformat()}"'})
    out: dict[str, list] = {}
    for dp in pts:
        e = dp.get("exercise") or {}
        iv = e.get("interval") or {}
        st = iv.get("startTime")
        off = _secs(iv.get("startUtcOffset"))
        try:
            local = datetime.fromisoformat(st.replace("Z", "+00:00")) + timedelta(seconds=off or 0)
        except (AttributeError, TypeError, ValueError):
            continue
        d = local.date().isoformat()
        if not _in_window(d, start, end):
            continue
        m = e.get("metricsSummary") or {}
        z = m.get("heartRateZoneDurations") or {}
        row = {"type": str(e.get("exerciseType") or "").lower(), "name": e.get("displayName"),
               "start": st, "end": iv.get("endTime"),
               "active_min": (lambda s: round(s / 60) if s else None)(_secs(e.get("activeDuration"))),
               "cal": _num(m.get("caloriesKcal"), int),
               "km": (lambda n: round(n / 1_000_000, 2) if n else None)(_num(m.get("distanceMillimeters"))),
               "steps": _num(m.get("steps"), int),
               "avg_hr": _num(m.get("averageHeartRateBeatsPerMinute"), int),
               "azm": _num(m.get("activeZoneMinutes"), int),
               "zones_min": {k.replace("Time", ""): (_secs(v) or 0) // 60 for k, v in z.items()
                             if (_secs(v) or 0) >= 60} or None,
               "pace_min_km": (lambda s: round(s * 1000 / 60, 1) if s else None)(_num(m.get("averagePaceSecondsPerMeter"))),
               "elev_m": (lambda n: round(n / 1000) if n else None)(_num(m.get("elevationGainMillimeters")))}
        out.setdefault(d, []).append({k: v for k, v in row.items() if v not in (None, "", {})})
    for rows in out.values():
        rows.sort(key=lambda r: r.get("start") or "")
    return out


def get_body_fat_by_day(access_token: str, start: date, end: date) -> dict[str, float]:
    since = datetime(start.year, start.month, start.day, tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    pts = _list_all(access_token, "/users/me/dataTypes/body-fat/dataPoints",
                    {"filter": f'body_fat.sample_time.physical_time >= "{since}"'})
    out = {}
    for dp in pts:
        v = dp.get("bodyFat") or {}
        d = _date_of(((v.get("sampleTime") or {}).get("civilTime") or {}).get("date"))
        n = _r1(v.get("percentage"))
        if n and _in_window(d, start, end):
            out[d] = n
    return out


def get_weight_samples(access_token: str, start: date) -> list[dict]:
    """Weight samples since `start` (UTC midnight). Each: {name, sample_time_iso, lbs}.
    The REST schema documents weightGrams; the RPC schema says weight_kg — accept both."""
    since = datetime(start.year, start.month, start.day, tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    pts = _list_all(access_token, "/users/me/dataTypes/weight/dataPoints",
                    {"filter": f'weight.sample_time.physical_time >= "{since}"'})
    out = []
    for dp in pts:
        w = dp.get("weight") or {}
        kg = _num(w.get("weightKg"))
        if kg is None and w.get("weightGrams") is not None:
            g = _num(w.get("weightGrams"))
            kg = g / 1000.0 if g is not None else None
        st = (w.get("sampleTime") or {})
        when = st.get("physicalTime") or st.get("civilTime")
        if kg and dp.get("name"):
            out.append({"name": dp["name"], "sample_time": when, "lbs": round(kg * 2.20462, 1)})
    return out


base.register(GoogleHealthProvider())
