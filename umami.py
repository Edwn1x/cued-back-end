"""Website numbers for the team dashboard, read from Umami (2026-12-22).

cued.fit already reports to Umami Cloud: cookieless page views and visits, where people came
from, and the sign-up events the site fires (signup-open, signup-step, signup-submit, qr-scan;
see the site repo's CLAUDE.md). This module asks Umami's API for the same totals its own
dashboard shows, so the team sees them beside the product numbers without an Umami login.

  configured()   there is a way in: an API key (config.UMAMI_API_KEY; Umami's API needs a paid
                 plan) or the site's share link (config.UMAMI_SHARE_URL; free). With neither
                 the Website page shows sign-ups only.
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

The share link (founder, 2026-12-22: "lets do the public share link", so the numbers cost
nothing). A share link is the read-only page Umami makes for a website when its owner
switches sharing on. That page gets its numbers by trading the code in the link for a token
(GET <api>/share/<code> -> {token, websiteId}) and sending the token back on the same
/websites/<id>/... reads this module already makes, as `x-umami-share-token`, with
`x-umami-share-context` set (src/app/api/share/[slug]/route.ts, src/lib/auth.ts,
src/components/hooks/useApi.ts in Umami's source). This is the page's own plumbing, not a
published API: Umami can change it without notice, and if it does the Website page says it
could not reach the analytics and the rest of the dashboard carries on. Anyone holding the
link can see the same site totals, so it is kept in a variable, not in the code. Sharing can
be limited to some sections in Umami; a read for a section that is switched off fails on its
own and leaves that block empty.
"""
from __future__ import annotations

import logging
import re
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
    "ZA": "South Africa", "LT": "Lithuania", "NZ": "New Zealand", "PL": "Poland", "PT": "Portugal", "NO": "Norway",
    "DK": "Denmark", "FI": "Finland", "BE": "Belgium", "AT": "Austria", "TR": "Turkey", "IL": "Israel",
    "AE": "United Arab Emirates", "SA": "Saudi Arabia", "EG": "Egypt", "KE": "Kenya", "AR": "Argentina",
    "CL": "Chile", "CO": "Colombia", "PE": "Peru", "MY": "Malaysia", "BD": "Bangladesh", "UA": "Ukraine",
    "RO": "Romania", "CZ": "Czechia", "GR": "Greece", "HU": "Hungary", "RU": "Russia",
    "DZ": "Algeria", "MA": "Morocco", "GH": "Ghana", "ET": "Ethiopia", "LK": "Sri Lanka", "NP": "Nepal",
}


# Where a share link's reads go. Umami Cloud serves them per region under /analytics/<region>/api
# (seen 2026-12-22: /analytics/us/api/share/<code> answers in JSON, /api/share/<code> is a web
# page); a self-hosted Umami serves them under /api. Tried in this order, the one that knows
# the code is kept.
SHARE_API_PATHS = ("/analytics/us/api", "/analytics/eu/api", "/api")
SHARE_TOKEN_S = 3600     # trade the code for a fresh token this often
SHARE_RETRY_S = 60       # a refused token is traded in again at most this often
_SHARE_LINK = re.compile(r"^(https://[A-Za-z0-9.-]+(?::\d+)?)/share/([A-Za-z0-9]{8,50})(?:[/?#].*)?$")
_share: dict = {}
_share_lock = threading.Lock()


class ShareLinkError(RuntimeError):
    """The share link was not accepted: sharing switched off, a new link made, or Umami moved."""


def share_link() -> tuple[str, str] | None:
    """(where Umami lives, the code) out of config.UMAMI_SHARE_URL, or None when there is no
    usable link. https only: the code is all that guards the numbers."""
    m = _SHARE_LINK.match((config.UMAMI_SHARE_URL or "").strip())
    return (m.group(1), m.group(2)) if m else None


def mode() -> str | None:
    """How the numbers are read: "key" (the API, when a key is set), "share" (the share link),
    or None. A key wins: it is the published way in."""
    if config.UMAMI_API_KEY and config.UMAMI_WEBSITE_ID:
        return "key"
    return "share" if share_link() else None


def configured() -> bool:
    return mode() is not None


def clear_cache() -> None:
    with _lock:
        _cache.clear()
    with _share_lock:
        _share.clear()


def _share_session(*, refused: bool = False) -> dict:
    """The token for the share link, and where to use it: {"api", "website", "token", "at"}.
    Kept for SHARE_TOKEN_S. `refused` = a read just came back 401/403 with it: trade the code
    in again, unless that was done moments ago (a section switched off answers 401 every time)."""
    link = share_link()
    if not link:
        raise ShareLinkError("no share link")
    origin, code = link
    with _share_lock:
        age = time.monotonic() - _share["at"] if _share else None
        if _share and _share.get("link") == link and age < (SHARE_RETRY_S if refused else SHARE_TOKEN_S):
            return dict(_share)
        known = _share.get("api") if _share.get("link") == link else None
        paths = ([known[len(origin):]] if known else []) + [p for p in SHARE_API_PATHS if origin + p != known]
        for path in paths:
            try:
                r = requests.get(f"{origin}{path}/share/{code}", headers={"Accept": "application/json"}, timeout=TIMEOUT_S)
                data = r.json() if r.status_code == 200 else None
            except (requests.RequestException, ValueError):
                data = None
            if isinstance(data, dict) and data.get("token") and data.get("websiteId"):
                _share.clear()
                _share.update({"link": link, "api": origin + path, "website": str(data["websiteId"]),
                               "token": str(data["token"]), "at": time.monotonic()})
                return dict(_share)
        _share.clear()
        raise ShareLinkError("share link not accepted")


def _get(path: str, params: dict):
    if mode() == "share":
        return _get_shared(path, params)
    url = f"{config.UMAMI_API_BASE.rstrip('/')}/websites/{config.UMAMI_WEBSITE_ID}/{path}"
    # Umami Cloud has documented the key under both headers at different times; send both.
    headers = {"Accept": "application/json", "Authorization": f"Bearer {config.UMAMI_API_KEY}",
               "x-umami-api-key": config.UMAMI_API_KEY}
    r = requests.get(url, params=params, headers=headers, timeout=TIMEOUT_S)
    r.raise_for_status()
    return r.json()


def _get_shared(path: str, params: dict):
    """One read the way Umami's own share page makes it."""
    def ask(sess):
        return requests.get(f"{sess['api']}/websites/{sess['website']}/{path}", params=params, timeout=TIMEOUT_S,
                            headers={"Accept": "application/json", "x-umami-share-token": sess["token"],
                                     "x-umami-share-context": "1"})
    sess = _share_session()
    r = ask(sess)
    if r.status_code in (401, 403):
        fresh = _share_session(refused=True)
        if fresh["token"] != sess["token"]:
            r = ask(fresh)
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
        "label_signups": values("signup-submit", "ref"),     # the same label, carried to the sent form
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
        "labels": _rows(raw.get("labels"), "value", "total", limit=0),
        "label_signups": _rows(raw.get("label_signups"), "value", "total", limit=0),
    }


POSTER_PREFIX = "poster-"      # the printed QR posters land as ?src=poster-<name> (the site's signup.js)


def posters(report: dict, limit: int = 4) -> list[dict]:
    """The printed posters, most scanned first: [{"label": "partner", "count": scans, "signups": n}].
    A scan is one landing with the poster's label; a sign-up is a sent form that still carried it."""
    if not report.get("ok"):
        return []
    sent = {r["label"]: r["count"] for r in report.get("label_signups") or []}
    out = [{"label": r["label"][len(POSTER_PREFIX):], "count": r["count"], "signups": sent.get(r["label"], 0)}
           for r in report.get("labels") or []
           if r["label"].startswith(POSTER_PREFIX) and len(r["label"]) > len(POSTER_PREFIX)]
    return out[:limit]


def site_report(days: int, now: datetime | None = None) -> dict:
    """→ {"connected": False} with no key and no share link; else the report ({"ok": True, ...}), the last good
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
