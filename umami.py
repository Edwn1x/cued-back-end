"""Website numbers for the team dashboard, read from Umami (2026-12-22).

cued.fit already reports to Umami Cloud: cookieless page views and visits, where people came
from, and the sign-up events the site fires (signup-open, signup-step, signup-submit, qr-scan;
see the site repo's CLAUDE.md). This module asks Umami's API for the same totals its own
dashboard shows, so the team sees them beside the product numbers without an Umami login.

  configured()   a key is set (config.UMAMI_API_KEY). Umami's API needs a plan with API
                 access; without a key the Website page shows sign-ups only.
  site_report()  everything the page draws for a run of whole Pacific days, the days before
                 them for comparison, cached for CACHE_S. Each read is separate: one that
                 fails leaves its block empty and the rest still draws. If nothing can be
                 read the last good report is served, marked stale.

Counts only. Umami holds no names, numbers or typed answers (the site never sends them), and
nothing here is tied to an account.

Shapes follow Umami's API as published in its source (umami-software/umami, the routes under
/api/websites/[websiteId]): stats = totals plus a `comparison` block, pageviews = {pageviews,
sessions} of {x, y} points, metrics = [{x, y}], event-data/values = [{value, total}]. Two
older shapes are read too (totals as {value, prev}; pages asked for as `url`), since the
hosted service has moved between them.
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

import config

logger = logging.getLogger(__name__)

PT = ZoneInfo("America/Los_Angeles")
TIMEOUT_S = 6
CACHE_S = 600            # a good report is reused this long
FAIL_CACHE_S = 60        # after a failed read, wait this long before asking again
TOP_N = 8
_cache: dict = {}
_lock = threading.Lock()

COUNTRIES = {
    "US": "United States", "CA": "Canada", "MX": "Mexico", "GB": "United Kingdom", "IN": "India",
    "CN": "China", "KR": "South Korea", "JP": "Japan", "DE": "Germany", "FR": "France", "ES": "Spain",
    "IT": "Italy", "NL": "Netherlands", "BR": "Brazil", "AU": "Australia", "SG": "Singapore",
    "PH": "Philippines", "VN": "Vietnam", "TW": "Taiwan", "HK": "Hong Kong", "ID": "Indonesia",
    "TH": "Thailand", "PK": "Pakistan", "NG": "Nigeria", "IE": "Ireland", "SE": "Sweden", "CH": "Switzerland",
}


def configured() -> bool:
    return bool(config.UMAMI_API_KEY and config.UMAMI_WEBSITE_ID)


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def _get(path: str, params: dict):
    url = f"{config.UMAMI_API_BASE.rstrip('/')}/websites/{config.UMAMI_WEBSITE_ID}/{path}"
    # Umami Cloud has documented the key under both headers at different times; send both.
    headers = {"Accept": "application/json", "Authorization": f"Bearer {config.UMAMI_API_KEY}",
               "x-umami-api-key": config.UMAMI_API_KEY}
    r = requests.get(url, params=params, headers=headers, timeout=TIMEOUT_S)
    r.raise_for_status()
    return r.json()


def _num(v) -> float:
    """A total as a number: plain, or the older {"value": n, "prev": m}."""
    if isinstance(v, dict):
        v = v.get("value")
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _prev(stats: dict, key: str):
    comp = stats.get("comparison")
    if isinstance(comp, dict) and key in comp:
        return _num(comp.get(key))
    v = stats.get(key)
    if isinstance(v, dict) and "prev" in v:
        return _num({"value": v.get("prev")})
    return None


def _rows(data, name="x", count="y", limit=TOP_N) -> list[dict]:
    out = []
    for r in data if isinstance(data, list) else []:
        if not isinstance(r, dict):
            continue
        label = r.get(name)
        n = int(_num(r.get(count)))
        if n > 0:
            out.append({"label": str(label) if label not in (None, "") else "", "count": n})
    out.sort(key=lambda r: -r["count"])
    return out[:limit] if limit else out


def window(days: int, now: datetime | None = None) -> tuple[datetime, datetime]:
    """The last `days` whole Pacific days as aware instants [start, end): the same days the
    product numbers on the dashboard cover."""
    local = (now.replace(tzinfo=timezone.utc) if now and now.tzinfo is None else now or datetime.now(timezone.utc)).astimezone(PT)
    end = datetime(local.year, local.month, local.day, tzinfo=PT)
    return end - timedelta(days=days), end


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _fetch(days: int, now: datetime | None) -> dict:
    start, end = window(days, now)
    rng = {"startAt": _ms(start), "endAt": _ms(end) - 1, "timezone": "America/Los_Angeles"}

    def metrics(kind, limit=TOP_N):
        return lambda: _get("metrics", {**rng, "type": kind, "limit": limit})

    def pages():
        try:
            return _get("metrics", {**rng, "type": "path", "limit": TOP_N})
        except requests.HTTPError as e:           # before Umami 3 the page dimension was `url`
            if e.response is not None and e.response.status_code == 400:
                return _get("metrics", {**rng, "type": "url", "limit": TOP_N})
            raise

    def values(event, prop):
        return lambda: _get("event-data/values", {**rng, "eventName": event, "propertyName": prop})

    jobs = {
        "stats": lambda: _get("stats", rng),
        "series": lambda: _get("pageviews", {**rng, "unit": "day"}),
        "pages": pages,
        "referrers": metrics("referrer"),
        "countries": metrics("country"),
        "devices": metrics("device"),
        "events": metrics("event", 50),
        "steps": values("signup-step", "name"),
        "sources": values("signup-open", "source"),
        "labels": values("qr-scan", "src"),
    }
    raw, errors = {}, {}
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {k: pool.submit(fn) for k, fn in jobs.items()}
        for k, f in futures.items():
            try:
                raw[k] = f.result(timeout=TIMEOUT_S * 3)
            except Exception as e:  # noqa: BLE001 - one block failing must not take the page down
                errors[k] = type(e).__name__
                status = getattr(getattr(e, "response", None), "status_code", None)
                logger.warning("UMAMI_READ_FAILED what=%s err=%s status=%s", k, type(e).__name__, status)
    if "stats" not in raw:
        return {"ok": False, "errors": errors}

    s = raw["stats"] if isinstance(raw["stats"], dict) else {}
    totals = {k: _num(s.get(k)) for k in ("pageviews", "visitors", "visits", "bounces", "totaltime")}
    prev = {k: _prev(s, k) for k in totals}

    def derived(t):
        visits = t.get("visits") or 0
        if not visits:
            return None, None
        return round(100.0 * (t.get("bounces") or 0) / visits), round((t.get("totaltime") or 0) / visits)

    bounce, visit_s = derived(totals)
    prev_bounce, prev_visit_s = derived(prev) if all(v is not None for v in prev.values()) else (None, None)

    day_keys = [(start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days)]
    series = {"views": {}, "visits": {}}
    pv = raw.get("series") if isinstance(raw.get("series"), dict) else {}
    for name, key in (("views", "pageviews"), ("visits", "sessions")):
        for p in pv.get(key) or []:
            if isinstance(p, dict) and p.get("x"):
                series[name][str(p["x"])[:10]] = int(_num(p.get("y")))
    events = {r["label"]: r["count"] for r in _rows(raw.get("events"), limit=0)}
    countries = [{**r, "label": COUNTRIES.get(r["label"].upper(), r["label"].upper() or "Unknown")} for r in _rows(raw.get("countries"))]
    return {
        "ok": True, "errors": errors, "days": days, "day_keys": day_keys,
        "visitors": int(totals["visitors"]), "visits": int(totals["visits"]), "views": int(totals["pageviews"]),
        "bounce_rate": bounce, "visit_seconds": visit_s,
        "prev": {"visitors": prev["visitors"], "visits": prev["visits"], "views": prev["pageviews"],
                 "bounce_rate": prev_bounce, "visit_seconds": prev_visit_s},
        "views_by_day": [series["views"].get(k, 0) for k in day_keys],
        "visits_by_day": [series["visits"].get(k, 0) for k in day_keys],
        "has_series": "series" in raw,
        "pages": _rows(raw.get("pages")),
        "referrers": [{**r, "label": r["label"] or "Direct or unknown"} for r in _rows(raw.get("referrers"))],
        "countries": countries,
        "devices": [{**r, "label": (r["label"] or "unknown").capitalize()} for r in _rows(raw.get("devices"))],
        "events": events,
        "steps": _rows(raw.get("steps"), "value", "total", limit=30),
        "sources": _rows(raw.get("sources"), "value", "total"),
        "labels": _rows(raw.get("labels"), "value", "total"),
    }


def site_report(days: int, now: datetime | None = None) -> dict:
    """→ {"connected": False} with no key; else the report ({"ok": True, ...}), the last good
    one with "stale": True when Umami can't be reached, or {"connected": True, "ok": False}."""
    if not configured():
        return {"connected": False, "ok": False}
    start, _ = window(days, now)
    key = (days, start.strftime("%Y-%m-%d"))
    t = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and hit["until"] > t:
            return hit["data"]
    try:
        data = _fetch(days, now)
    except Exception as e:  # noqa: BLE001
        logger.warning("UMAMI_REPORT_FAILED err=%s", type(e).__name__)
        data = {"ok": False, "errors": {"report": type(e).__name__}}
    data["connected"] = True
    data["fetched_at"] = datetime.now(timezone.utc).replace(tzinfo=None)
    with _lock:
        if data["ok"]:
            _cache[key] = {"until": t + CACHE_S, "data": data, "good": data}
        else:
            good = (_cache.get(key) or {}).get("good")
            if good:
                data = {**good, "stale": True}
            _cache[key] = {"until": t + FAIL_CACHE_S, "data": data, "good": good}
    return data
