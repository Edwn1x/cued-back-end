"""Everything the watch sends, in front of the coach (WEARABLE_FULL_ENABLED, on for the trial list first).

Founder, 2026-12-29, after asking the coach for "the best detailed breakdown of my sleep" and getting last night's
hours, one bed and wake time and a 7-day average: "lets give it all the info that google health currently gives us, we
need as much as possible for a detailed informed coaching". The sync (integrations/google_health_sync.py) keeps it in
wearable_days.detail; this builds the `## WEARABLE` block from it in place of the short one:

- last night whole: in bed and asleep, the four stages and how soon deep and REM came, every awake stretch of five
  minutes or more with its clock times, brief stirs, how long it took to fall asleep, and the overnight readings
  (HRV and deep-sleep HRV, heart rate outside REM, breathing by stage, blood oxygen, skin temperature against their
  own usual)
- naps, today's and yesterday's movement (steps, distance, active minutes by level, Active Zone Minutes by zone, the
  day's heart rate low / average / high, time in each zone, sitting time, calories) and each session the watch
  recorded, their heart-rate zones, cardio fitness when the device gives it
- the last two weeks night by night, then the pattern: the spread of bed and wake times, typical drift from their
  usual bedtime, averages of sleep and each stage, the shortest and longest night, and the nights with nothing

Numbers are computed here; the coach reads, it does not add up. A night stored before the full read began has only
the four old numbers and shows only those.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from statistics import median
from zoneinfo import ZoneInfo

import config

SOURCE = "google_health"
FRESH_MAX_AGE_DAYS = 3


def _tz(user) -> ZoneInfo:
    try:
        return ZoneInfo(getattr(user, "user_timezone", None) or "America/Los_Angeles")
    except Exception:  # noqa: BLE001
        return ZoneInfo("America/Los_Angeles")


def _hm(minutes) -> str:
    if minutes is None:
        return "?"
    m = int(round(minutes))
    if m < 60:
        return f"{m}m"
    return f"{m // 60}h{m % 60:02d}m"


def _local(ts, tz) -> datetime | None:
    """A naive-UTC datetime or an RFC3339 string → aware local time."""
    if ts is None:
        return None
    if isinstance(ts, str):
        try:
            ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(tz)


def _clock(ts, tz) -> str:
    t = _local(ts, tz)
    return t.strftime("%-I:%M%p").lower() if t else "?"


def _day_label(d: str) -> str:
    x = date.fromisoformat(d)
    return f"{x.strftime('%a')} {x.month}/{x.day}"


def _pct(part, whole) -> str:
    return f"{round(100 * part / whole)}%" if part is not None and whole else "?"


def _since_evening(t: datetime) -> int:
    """Minutes after 6pm, so a bedtime of 11pm and one of 5am fall in order on one line."""
    return (t.hour * 60 + t.minute - 18 * 60) % 1440


def _clock_of_evening_minutes(m: float) -> str:
    total = int(round(m + 18 * 60)) % 1440
    return datetime(2000, 1, 1, total // 60, total % 60).strftime("%-I:%M%p").lower()


def _clock_of_day_minutes(m: float) -> str:
    total = int(round(m)) % 1440
    return datetime(2000, 1, 1, total // 60, total % 60).strftime("%-I:%M%p").lower()


def _stage_min(det: dict, name: str):
    return ((det.get("stages") or {}).get(name) or {}).get("min")


# ── the pieces ──────────────────────────────────────────────────────────────────────────────────────────────────

def _night_lines(row, tz) -> list[str]:
    det = (row.detail or {}).get("sleep") or {}
    asleep = row.sleep_minutes
    in_bed = det.get("in_bed")
    head = f"fell asleep {_clock(row.sleep_start, tz)}, up {_clock(row.sleep_end, tz)}. {_hm(asleep)} asleep"
    if in_bed:
        head += f" of {_hm(in_bed)} in bed ({_pct(asleep, in_bed)})"
    elif row.sleep_efficiency:
        head += f" ({row.sleep_efficiency}% of the time in bed)"
    if det.get("nap"):
        head += "; the watch marked it a nap, no main sleep ended that day"
    lines = [head + "."]
    st = det.get("stages") or {}
    if any(k in st for k in ("deep", "rem", "light")):
        parts = [f"{name} {_hm(_stage_min(det, key))} ({_pct(_stage_min(det, key), asleep)})"
                 for key, name in (("light", "light"), ("deep", "deep"), ("rem", "REM")) if key in st]
        if "awake" in st:
            parts.append(f"awake {_hm(_stage_min(det, 'awake'))}")
        s = "stages: " + ", ".join(parts)
        first = det.get("first_after") or {}
        if first:
            s += ". First " + " and first ".join(f"{'REM' if k == 'rem' else k} {v} min after lying down"
                                                for k, v in sorted(first.items()))
        lines.append(s)
    elif st:                                              # a CLASSIC night: asleep / restless / awake
        lines.append("tracked without stages: " + ", ".join(f"{k} {_hm(v.get('min'))}" for k, v in st.items()))
    wake_bits = []
    stretches = det.get("awake_stretches") or []
    if stretches:
        longest = sorted(stretches, key=lambda x: -x[2])
        wake_bits.append(f"{len(stretches)} time{'s' if len(stretches) != 1 else ''} awake 5 min or more: " + "; ".join(
            f"{_clock(a, tz)}–{_clock(b, tz)} ({_hm(m)})" for a, b, m in sorted(longest[:6], key=lambda x: x[0])))
    if det.get("short_wakes") is not None:
        wake_bits.append(f"{det['short_wakes']} brief stirs")
    if det.get("to_fall_asleep"):
        wake_bits.append(f"took {_hm(det['to_fall_asleep'])} to fall asleep")
    if det.get("after_wake"):
        wake_bits.append(f"lay {_hm(det['after_wake'])} in bed after waking")
    if wake_bits:
        lines.append("woke: " + ", ".join(wake_bits))
    over = _overnight(row)
    if over:
        lines.append("overnight: " + over)
    return lines


def _overnight(row) -> str:
    d = row.detail or {}
    bits = []
    hrv = d.get("hrv") or {}
    if row.hrv_rmssd or hrv.get("avg"):
        s = f"HRV {round(row.hrv_rmssd or hrv.get('avg'))}ms"
        if hrv.get("deep"):
            s += f" (in deep sleep {round(hrv['deep'])}ms)"
        bits.append(s)
    if hrv.get("non_rem_hr"):
        bits.append(f"heart rate outside REM {hrv['non_rem_hr']}")
    if row.resting_hr:
        bits.append(f"resting heart rate {row.resting_hr}")
    if d.get("breathing"):
        s = f"breathing {d['breathing']}/min"
        by = d.get("breathing_by_stage") or {}
        named = [f"{'REM' if k == 'rem' else k} {by[k]}" for k in ("deep", "light", "rem") if by.get(k)]
        if named:
            s += " (" + ", ".join(named) + ")"
        bits.append(s)
    sp = d.get("spo2") or {}
    if sp.get("avg"):
        s = f"blood oxygen {sp['avg']}%"
        if sp.get("low") and sp.get("high"):
            s += f" ({sp['low']}–{sp['high']})"
        bits.append(s)
    tmp = d.get("skin_temp") or {}
    if tmp.get("vs_usual") is not None:
        v = tmp["vs_usual"]
        word = "above" if v > 0 else "below"
        s = (f"skin temperature {abs(v):.1f}°C {word} their usual" if abs(v) >= 0.05
             else "skin temperature at their usual")
        if tmp.get("usual_spread"):
            s += f" (it usually moves about {tmp['usual_spread']:.1f}°C night to night)"
        bits.append(s)
    return ", ".join(bits)


def _naps(rows, tz, days: list[str]) -> str | None:
    found = []
    for r in rows:
        if r.day in days:
            for n in (r.detail or {}).get("naps") or []:
                found.append(f"{_day_label(r.day)} {_clock(n.get('start'), tz)}–{_clock(n.get('end'), tz)}, "
                             f"{_hm(n.get('asleep'))} asleep")
    return "; ".join(found) if found else None


def _day_line(row) -> str:
    d = row.detail or {}
    bits = []
    if row.steps is not None:
        bits.append(f"{row.steps:,} steps")
    if d.get("distance_km"):
        bits.append(f"{d['distance_km']} km")
    if d.get("floors"):
        bits.append(f"{d['floors']} floors")
    if d.get("climb_m"):
        bits.append(f"{d['climb_m']} m climbed")
    am = d.get("active_min") or {}
    if am:
        bits.append("active minutes " + ", ".join(f"{k} {v}" for k, v in am.items()))
    azm = d.get("azm") or {}
    if azm:
        total = sum(azm.values())
        named = [f"{k.replace('_', ' ')} {v}" for k, v in azm.items() if v]
        bits.append(f"Active Zone Minutes {total}" + (f" ({', '.join(named)})" if named else ""))
    elif row.active_minutes is not None:
        bits.append(f"Active Zone Minutes {row.active_minutes}")
    hr = d.get("hr") or {}
    if hr.get("low") and hr.get("high"):
        bits.append(f"heart rate {hr['low']}–{hr['high']}" + (f", average {hr['avg']}" if hr.get("avg") else ""))
    z = d.get("hr_zone_min") or {}
    if z:                                                 # the light zone is most of the day, sleep and sitting too
        above = [f"{k} {_hm(v)}" for k, v in z.items() if v and k != "light"]
        bits.append("heart rate above their light zone: " + (", ".join(above) if above else "none"))
    if d.get("sitting_min"):
        bits.append(f"sitting {_hm(d['sitting_min'])}")
    if d.get("active_cal"):
        bits.append(f"{d['active_cal']:,} active cal")
    if row.calories_out:
        bits.append(f"{row.calories_out:,} cal burned in all")
    return ", ".join(bits)


def _workout_lines(row, tz) -> list[str]:
    out = []
    for w in (row.detail or {}).get("workouts") or []:
        s = f"{w.get('name') or w.get('type') or 'session'} {_clock(w.get('start'), tz)}–{_clock(w.get('end'), tz)}"
        bits = []
        if w.get("active_min"):
            bits.append(f"{w['active_min']} min")
        if w.get("km"):
            bits.append(f"{w['km']} km")
        if w.get("pace_min_km"):
            p = w["pace_min_km"]
            bits.append(f"{int(p)}:{int(round((p % 1) * 60)):02d} per km")
        if w.get("steps"):
            bits.append(f"{w['steps']:,} steps")
        if w.get("avg_hr"):
            bits.append(f"average heart rate {w['avg_hr']}")
        if w.get("zones_min"):
            bits.append("zones " + ", ".join(f"{k} {v}m" for k, v in w["zones_min"].items()))
        if w.get("azm"):
            bits.append(f"{w['azm']} AZM")
        if w.get("elev_m"):
            bits.append(f"{w['elev_m']} m up")
        if w.get("cal"):
            bits.append(f"{w['cal']} cal")
        out.append(s + (": " + ", ".join(bits) if bits else ""))
    return out


def _table_line(row, tz) -> str:
    if not row.sleep_minutes:
        naps = (row.detail or {}).get("naps") or []
        tail = "".join(f", nap {_clock(n.get('start'), tz)}–{_clock(n.get('end'), tz)} ({_hm(n.get('asleep'))})" for n in naps)
        return f"{_day_label(row.day)}: no night recorded{tail}"
    det = (row.detail or {}).get("sleep") or {}
    s = f"{_day_label(row.day)}: {_clock(row.sleep_start, tz)}–{_clock(row.sleep_end, tz)}, {_hm(row.sleep_minutes)}"
    eff = (round(100 * row.sleep_minutes / det["in_bed"]) if det.get("in_bed") else row.sleep_efficiency)
    if eff:
        s += f" ({eff}%)"
    if det.get("stages"):
        st = [f"{n} {_hm(_stage_min(det, k))}" for k, n in (("deep", "deep"), ("rem", "REM")) if _stage_min(det, k) is not None]
        if st:
            s += ", " + ", ".join(st)
    stretches = det.get("awake_stretches") or []
    if stretches:
        a, b, m = max(stretches, key=lambda x: x[2])
        if m >= 20:
            s += f", awake {_clock(a, tz)}–{_clock(b, tz)}"
    if det.get("nap"):
        s += ", a nap"
    d = row.detail or {}
    if row.hrv_rmssd:
        s += f", HRV {round(row.hrv_rmssd)}"
    if row.resting_hr:
        s += f", resting HR {row.resting_hr}"
    if d.get("breathing"):
        s += f", breathing {d['breathing']}"
    if (d.get("skin_temp") or {}).get("vs_usual") is not None:
        v = d["skin_temp"]["vs_usual"]
        s += f", skin {v:+.1f}°C" if abs(v) >= 0.05 else ", skin at usual"
    for nap in d.get("naps") or []:
        s += f", nap {_clock(nap.get('start'), tz)}–{_clock(nap.get('end'), tz)} ({_hm(nap.get('asleep'))})"
    return s


def _pattern(nights, tz, n_days: int, missing: list[str]) -> list[str]:
    if len(nights) < 3:
        return []
    beds = [_since_evening(_local(r.sleep_start, tz)) for r in nights if r.sleep_start]
    ups = [(lambda t: t.hour * 60 + t.minute)(_local(r.sleep_end, tz)) for r in nights if r.sleep_end]
    mins = [r.sleep_minutes for r in nights]
    out = []
    if beds:
        mid = median(beds)
        drift = sum(abs(b - mid) for b in beds) / len(beds)
        out.append(f"fell asleep between {_clock_of_evening_minutes(min(beds))} and {_clock_of_evening_minutes(max(beds))}, "
                   f"usually around {_clock_of_evening_minutes(mid)}, and on a typical night {_hm(drift)} off that")
    if ups:
        mid = median(ups)
        drift = sum(abs(u - mid) for u in ups) / len(ups)
        out.append(f"up between {_clock_of_day_minutes(min(ups))} and {_clock_of_day_minutes(max(ups))}, usually around "
                   f"{_clock_of_day_minutes(mid)}, {_hm(drift)} off that on a typical day")
    short = min(nights, key=lambda r: r.sleep_minutes)
    long = max(nights, key=lambda r: r.sleep_minutes)
    out.append(f"asleep {_hm(sum(mins) / len(mins))} a night on average; shortest {_hm(short.sleep_minutes)} "
               f"({_day_label(short.day)}), longest {_hm(long.sleep_minutes)} ({_day_label(long.day)}); "
               f"{sum(1 for m in mins if m < 360)} under 6h, {sum(1 for m in mins if m >= 420)} of 7h or more")
    staged = [((r.detail or {}).get("sleep") or {}) for r in nights]
    staged = [d for d in staged if d.get("stages")]
    if staged:
        avg = {k: sum(_stage_min(d, k) or 0 for d in staged) / len(staged) for k in ("deep", "rem", "awake")}
        out.append(f"on the {len(staged)} night{'s' if len(staged) != 1 else ''} with stages: deep {_hm(avg['deep'])}, "
                   f"REM {_hm(avg['rem'])}, awake {_hm(avg['awake'])} on average")
    naps = [n for r in nights for n in ((r.detail or {}).get("naps") or [])]
    if naps:
        out.append(f"{len(naps)} nap{'s' if len(naps) != 1 else ''} besides, {_hm(sum(n.get('asleep') or 0 for n in naps))} in all")
    if missing:
        out.append(f"nothing recorded on {len(missing)} of the {n_days} nights ({', '.join(_day_label(d) for d in missing)}); "
                   "no data, not no sleep")
    return out


# ── the block ───────────────────────────────────────────────────────────────────────────────────────────────────

def context(user, session, integ, *, now: datetime | None = None) -> str:
    """`## WEARABLE (fitbit)` with everything the watch sent, or "" when there is nothing recent."""
    from models import WearableDay
    tz = _tz(user)
    from timefmt import utc_now
    ref = now or utc_now()                               # the context clock (timefmt.pinned_clock)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    today = ref.astimezone(tz).date()
    n = max(3, int(getattr(config, "WEARABLE_FULL_NIGHTS", 14)))
    days = [(today - timedelta(days=i)).isoformat() for i in range(n - 1, -1, -1)]
    rows = (session.query(WearableDay)
            .filter(WearableDay.user_id == user.id, WearableDay.provider == SOURCE, WearableDay.day >= days[0])
            .order_by(WearableDay.day.asc()).all())
    return render(user, rows, integ, ref=ref)


def render(user, rows, integ, *, ref: datetime) -> str:
    """The block from the rows (oldest first). Kept apart from the query so it can be read on any set of rows."""
    tz = _tz(user)
    today = ref.astimezone(tz).date()
    n = max(3, int(getattr(config, "WEARABLE_FULL_NIGHTS", 14)))
    days = [(today - timedelta(days=i)).isoformat() for i in range(n - 1, -1, -1)]
    rows = [r for r in rows if r.day >= days[0]]
    if rows:                                              # a watch connected a few days ago: its days, not empty ones
        days = [d for d in days if d >= rows[0].day]
    by_day = {r.day: r for r in rows}
    fresh_cutoff = (today - timedelta(days=FRESH_MAX_AGE_DAYS)).isoformat()
    if not any(r.day >= fresh_cutoff for r in rows):
        return ("## WEARABLE (fitbit)\nconnected but nothing synced in the last few days — their "
                "watch may not have synced to the Fitbit / Google Health app. Don't mention it unless they ask.")
    today_s, yday_s = today.isoformat(), (today - timedelta(days=1)).isoformat()
    lines = ["## WEARABLE (fitbit)"]
    synced = getattr(integ, "updated_at", None)
    if synced:
        mins = int((ref.replace(tzinfo=None) - synced).total_seconds() // 60) if ref.tzinfo else 0
        lines.append("Everything their watch sends, " + (f"synced {mins} min ago" if mins < 120 else f"synced {mins // 60}h ago")
                     + ". Times are their clock.")

    nights = [by_day[d] for d in days if d in by_day and by_day[d].sleep_minutes]
    last = by_day.get(today_s) if (by_day.get(today_s) and by_day[today_s].sleep_minutes) else None
    if last:
        lines.append(f"\nLast night (ended {_day_label(today_s)}):")
    elif nights:
        last = nights[-1]
        lines.append(f"\nLast night's sleep has not come in from the watch yet. The most recent night (ended "
                     f"{_day_label(last.day)}):")
    if last:
        lines += [("- " + x) for x in _night_lines(last, tz)]
    naps = _naps(rows, tz, [yday_s, today_s])
    lines.append(f"Naps yesterday and today: {naps}." if naps else "Naps yesterday and today: none recorded.")

    for label, d in (("Today so far", today_s), ("Yesterday", yday_s)):
        r = by_day.get(d)
        if not r:
            continue
        dl = _day_line(r)
        if dl:
            lines.append(f"\n{label} ({_day_label(d)}): {dl}.")
        for w in _workout_lines(r, tz):
            lines.append(f"- recorded by the watch: {w}")

    zones = vo2 = None
    for r in reversed(rows):
        zones = zones or (r.detail or {}).get("hr_zones")
        vo2 = vo2 or (r.detail or {}).get("vo2")
    if zones:
        named = []
        for name, lo, hi in zones:
            named.append(f"{name} {lo}–{hi}" if hi and hi < 220 else f"{name} {lo}+")
        lines.append("\nTheir heart-rate zones, as the watch sets them: " + ", ".join(named) + ".")
    if vo2:
        lines.append(f"Cardio fitness (VO2 max): {vo2.get('vo2max')}" + (f", {vo2['level'].lower()}" if vo2.get("level") else "") + ".")
    rhr = [r.resting_hr for r in rows if r.resting_hr]
    hrv = [r.hrv_rmssd for r in rows if r.hrv_rmssd]
    if rhr or hrv:
        base = []
        if rhr:
            base.append(f"resting heart rate {round(sum(rhr) / len(rhr))} (from {min(rhr)} to {max(rhr)})")
        if hrv:
            base.append(f"HRV {round(sum(hrv) / len(hrv))}ms (from {round(min(hrv))} to {round(max(hrv))})")
        lines.append(f"Their {n}-day usual: " + ", ".join(base) + ".")

    lines.append(f"\nThe last {len(days)} nights, by the morning each ended (asleep–up, time asleep, share of time in bed asleep, "
                 "deep, REM, a long awake stretch, HRV, resting heart rate, breathing, skin temperature against usual):")
    missing = []
    for d in days:
        r = by_day.get(d)
        if r and r.sleep_minutes:
            lines.append("- " + _table_line(r, tz))
        elif d != today_s:
            missing.append(d)
            if r and (r.detail or {}).get("naps"):
                lines.append("- " + _table_line(r, tz))
            else:
                lines.append(f"- {_day_label(d)}: nothing recorded")
    pattern = _pattern(nights, tz, len(days) - (0 if last and last.day == today_s else 1), missing)
    if pattern:
        lines.append(f"\nOver these nights: " + "; ".join(pattern) + ".")
    steps = [(d, by_day[d].steps) for d in days if d in by_day and by_day[d].steps is not None and d != today_s]
    if steps:
        lines.append("Steps by day: " + ", ".join(f"{_day_label(d)} {s:,}" for d, s in steps) + ".")

    lines.append("\nThese come from a wrist device: estimates, not a medical reading. It is everything the watch gives, "
                 "so when they ask about their sleep, recovery, a walk or a run, or how a day went, answer from all of it; "
                 "the rest of the time, a number only where it changes the plan. Scale weight is in WEIGHT.")
    return "\n".join(lines)


__all__ = ["context", "render"]
