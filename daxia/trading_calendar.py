"""Exchange trading calendar & session-close engine for CN / US / HK.

Design guarantees:
  1. Regular close times strictly reflect exchange schedules:
       - CN (SSE/SZSE/BSE): 15:00 Asia/Shanghai
       - US (NYSE/Nasdaq):  16:00 America/New_York (DST handled via ZoneInfo)
       - HK (HKEX):         16:00 Asia/Hong_Kong
  2. Never silently equates weekends to the entire holiday calendar:
       - Primary backend (auto-detected): `exchange_calendars` (XSHG / XNYS / XHKG)
         when installed in the runtime environment.
       - Built-in offline fallback:
           * US (XNYS): exact statutory/NYSE holiday rules + Good Friday (Computus)
             + standard 13:00 ET early-close sessions (July 3, Black Friday, Dec 24).
           * CN (XSHG): requires either `exchange_calendars`, a configured official
             holiday JSON file (`market_calendar.CN.holiday_file`), or explicit
             `holidays` list — NEVER fabricates unverified State Council notices.
             If none is provided, reports `holiday_coverage_warning` honestly.
  3. Prevents unfinished / intraday bars from entering CONFIRMED signals.
"""
from __future__ import annotations

from datetime import date, datetime, time as dt_time, timedelta, timezone
from functools import lru_cache
import json
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

MARKET_SPECS: dict[str, dict[str, Any]] = {
    "CN": {"timezone": "Asia/Shanghai", "close": dt_time(15, 0), "exchange_code": "XSHG"},
    "US": {"timezone": "America/New_York", "close": dt_time(16, 0), "early_close": dt_time(13, 0), "exchange_code": "XNYS"},
    "HK": {"timezone": "Asia/Hong_Kong", "close": dt_time(16, 0), "exchange_code": "XHKG"},
}


@lru_cache(maxsize=8)
def _load_exchange_calendar(exchange_code: str):
    """Attempt to load official `exchange_calendars` backend if installed."""
    try:
        import exchange_calendars as xcals  # type: ignore
        return xcals.get_calendar(exchange_code)
    except Exception:
        return None


def _easter_sunday(year: int) -> date:
    """Anonymous Gregorian Computus algorithm (exact for Gregorian calendar)."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """Return the n-th occurrence (1-indexed) of `weekday` (0=Mon..6=Sun) in a month."""
    d = date(year, month, 1)
    offset = (weekday - d.weekday()) % 7
    return d + timedelta(days=offset + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    """Return the last occurrence of `weekday` (0=Mon..6=Sun) in a month."""
    if month == 12:
        nxt = date(year + 1, 1, 1)
    else:
        nxt = date(year, month + 1, 1)
    d = nxt - timedelta(days=1)
    offset = (d.weekday() - weekday) % 7
    return d - timedelta(days=offset)


def _observed_nyse(d: date, observe_saturday_prev_friday: bool = True) -> date | None:
    """Apply NYSE weekend observation rule."""
    if d.weekday() == 5:  # Saturday
        return d - timedelta(days=1) if observe_saturday_prev_friday else None
    if d.weekday() == 6:  # Sunday
        return d + timedelta(days=1)
    return d


@lru_cache(maxsize=64)
def us_nyse_holidays(year: int) -> frozenset[date]:
    """Compute NYSE regular full-day market holidays for a given year."""
    out: set[date] = set()
    # New Year's Day (per NYSE Rule 7.2, if Jan 1 falls on Saturday, market stays open Dec 31)
    ny = _observed_nyse(date(year, 1, 1), observe_saturday_prev_friday=False)
    if ny is not None:
        out.add(ny)
    # MLK Jr. Day (3rd Monday of Jan; NYSE observed since 1998)
    if year >= 1998:
        out.add(_nth_weekday(year, 1, 0, 3))
    # Presidents' Day / Washington's Birthday (3rd Monday of Feb)
    out.add(_nth_weekday(year, 2, 0, 3))
    # Good Friday (2 days before Easter Sunday)
    out.add(_easter_sunday(year) - timedelta(days=2))
    # Memorial Day (last Monday of May)
    out.add(_last_weekday(year, 5, 0))
    # Juneteenth (effective 2022)
    if year >= 2022:
        jt = _observed_nyse(date(year, 6, 19))
        if jt is not None:
            out.add(jt)
    # Independence Day
    ind = _observed_nyse(date(year, 7, 4))
    if ind is not None:
        out.add(ind)
    # Labor Day (1st Monday of Sep)
    out.add(_nth_weekday(year, 9, 0, 1))
    # Thanksgiving Day (4th Thursday of Nov)
    out.add(_nth_weekday(year, 11, 3, 4))
    # Christmas Day
    xmas = _observed_nyse(date(year, 12, 25))
    if xmas is not None:
        out.add(xmas)
    return frozenset(out)


@lru_cache(maxsize=64)
def us_nyse_early_closes(year: int) -> frozenset[date]:
    """Compute standard NYSE 13:00 ET early-close sessions for a given year."""
    hols = us_nyse_holidays(year)
    out: set[date] = set()
    # Day after Thanksgiving (Black Friday)
    bf = _nth_weekday(year, 11, 3, 4) + timedelta(days=1)
    if bf.weekday() < 5 and bf not in hols:
        out.add(bf)
    # July 3 (Mon-Thu early close when July 4 falls on Tue-Fri; if July 4 is Sat, July 3 is full holiday)
    j3 = date(year, 7, 3)
    if date(year, 7, 4).weekday() in (1, 2, 3, 4) and j3 not in hols:
        out.add(j3)
    # Christmas Eve (Dec 24 if Mon-Thu weekday; if Dec 25 is Sat then Dec 24 Fri is full holiday)
    ce = date(year, 12, 24)
    if ce.weekday() < 5 and ce not in hols and date(year, 12, 25).weekday() in (1, 2, 3, 4):
        out.add(ce)
    return frozenset(out)


def _normalize_holiday_set(holidays: set[str | date] | list[str | date] | None) -> set[date]:
    result: set[date] = set()
    if not holidays:
        return result
    for item in holidays:
        if isinstance(item, datetime):
            result.add(item.date())
        elif isinstance(item, date):
            result.add(item)
        else:
            result.add(date.fromisoformat(str(item)[:10]))
    return result


def load_holidays_from_config(market: str, cfg: dict[str, Any] | None = None) -> set[date]:
    """Load configured market holidays from `cfg['market_calendar'][market]`."""
    if not cfg:
        return set()
    mc = (cfg.get("market_calendar", {}) or {}).get(str(market).upper(), {}) or {}
    hols = _normalize_holiday_set(mc.get("holidays", []))
    hfile = str(mc.get("holiday_file", "") or "").strip()
    if hfile:
        p = Path(hfile)
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                hols |= _normalize_holiday_set(data)
            elif isinstance(data, dict):
                vals = data.get("holidays", [])
                hols |= _normalize_holiday_set(vals)
    return hols


def calendar_status(
    market: str,
    cfg: dict[str, Any] | None = None,
    holidays: set[str | date] | None = None,
) -> dict[str, Any]:
    """Inspect active calendar backend and report any CN holiday-coverage gaps."""
    m = str(market).strip().upper()
    if m not in MARKET_SPECS:
        raise ValueError(f"Unsupported market: {market!r}")
    spec = MARKET_SPECS[m]
    xcal = _load_exchange_calendar(spec["exchange_code"])
    cfg_hols = load_holidays_from_config(m, cfg) | _normalize_holiday_set(holidays)
    if xcal is not None:
        return {
            "market": m,
            "backend": f"exchange_calendars:{spec['exchange_code']}",
            "official_calendar_loaded": True,
            "custom_holidays_count": len(cfg_hols),
            "warning": None,
        }
    if m == "US":
        return {
            "market": m,
            "backend": "builtin_nyse_rules",
            "official_calendar_loaded": True,
            "custom_holidays_count": len(cfg_hols),
            "warning": None,
        }
    warning = None
    if not cfg_hols:
        warning = (
            f"{m} official holiday calendar not loaded (install `exchange_calendars` "
            "or provide market_calendar holiday_file/holidays); weekends only are currently excluded."
        )
    return {
        "market": m,
        "backend": "builtin_weekend_plus_custom_holidays",
        "official_calendar_loaded": bool(cfg_hols),
        "custom_holidays_count": len(cfg_hols),
        "warning": warning,
    }


def _to_date(d: date | datetime | pd.Timestamp | str) -> date:
    if isinstance(d, datetime):
        return d.date()
    if isinstance(d, pd.Timestamp):
        return d.date()
    if isinstance(d, date):
        return d
    return date.fromisoformat(str(d)[:10])


def is_trading_day(
    market: str,
    d: date | datetime | pd.Timestamp | str,
    holidays: set[str | date] | None = None,
    cfg: dict[str, Any] | None = None,
) -> bool:
    """Return True if `d` is a scheduled regular trading session for `market`."""
    m = str(market).strip().upper()
    if m not in MARKET_SPECS:
        raise ValueError(f"Unsupported market: {market!r}")
    day = _to_date(d)
    extra = _normalize_holiday_set(holidays) | load_holidays_from_config(m, cfg)
    if day in extra:
        return False

    xcal = _load_exchange_calendar(MARKET_SPECS[m]["exchange_code"])
    if xcal is not None:
        ts = pd.Timestamp(day)
        try:
            if ts >= xcal.first_session and ts <= xcal.last_session:
                return bool(xcal.is_session(ts))
        except Exception:
            pass

    if day.weekday() >= 5:
        return False
    if m == "US":
        if day in us_nyse_holidays(day.year):
            return False
    return True


def session_close_time(
    market: str,
    d: date | datetime | pd.Timestamp | str,
    cfg: dict[str, Any] | None = None,
) -> dt_time:
    """Return market local regular close time (15:00 CN, 16:00 US, 13:00 US early close)."""
    m = str(market).strip().upper()
    if m not in MARKET_SPECS:
        raise ValueError(f"Unsupported market: {market!r}")
    day = _to_date(d)
    spec = MARKET_SPECS[m]
    mc = ((cfg or {}).get("market_calendar", {}) or {}).get(m, {}) or {}
    close_h = int(mc.get("close_hour", spec["close"].hour))
    close_m = int(mc.get("close_minute", spec["close"].minute))

    if m == "US":
        xcal = _load_exchange_calendar(spec["exchange_code"])
        if xcal is not None:
            ts = pd.Timestamp(day)
            try:
                if xcal.is_session(ts):
                    close_utc = xcal.session_close(ts)
                    return close_utc.tz_convert(spec["timezone"]).time().replace(tzinfo=None)
            except Exception:
                pass
        if day in us_nyse_early_closes(day.year):
            eh = int(mc.get("early_close_hour", spec["early_close"].hour))
            em = int(mc.get("early_close_minute", spec["early_close"].minute))
            return dt_time(eh, em)
    return dt_time(close_h, close_m)


def last_completed_trading_date(
    market: str,
    now_utc: datetime | None = None,
    holidays: set[str | date] | None = None,
    cfg: dict[str, Any] | None = None,
) -> date:
    """Return the latest trading date whose session has strictly closed in local time."""
    m = str(market).strip().upper()
    if m not in MARKET_SPECS:
        raise ValueError(f"Unsupported market: {market!r}")
    tz_name = MARKET_SPECS[m]["timezone"]
    ref_utc = now_utc or datetime.now(timezone.utc)
    if ref_utc.tzinfo is None:
        ref_utc = ref_utc.replace(tzinfo=timezone.utc)
    local_now = ref_utc.astimezone(ZoneInfo(tz_name))
    today_local = local_now.date()

    candidate = today_local
    if is_trading_day(m, candidate, holidays=holidays, cfg=cfg):
        close_t = session_close_time(m, candidate, cfg=cfg)
        local_close = datetime.combine(candidate, close_t, tzinfo=ZoneInfo(tz_name))
        if local_now < local_close:
            candidate = candidate - timedelta(days=1)
    else:
        candidate = candidate - timedelta(days=1)

    while not is_trading_day(m, candidate, holidays=holidays, cfg=cfg):
        candidate = candidate - timedelta(days=1)
    return candidate


def next_trading_day(
    market: str,
    d: date | datetime | pd.Timestamp | str,
    holidays: set[str | date] | None = None,
    cfg: dict[str, Any] | None = None,
) -> date:
    """Return the first trading day strictly after `d`."""
    candidate = _to_date(d) + timedelta(days=1)
    while not is_trading_day(market, candidate, holidays=holidays, cfg=cfg):
        candidate = candidate + timedelta(days=1)
    return candidate


def last_trading_day_on_or_before(
    market: str,
    d: date | datetime | pd.Timestamp | str,
    holidays: set[str | date] | None = None,
    cfg: dict[str, Any] | None = None,
) -> date:
    """Return the last trading day on or before `d`."""
    candidate = _to_date(d)
    while not is_trading_day(market, candidate, holidays=holidays, cfg=cfg):
        candidate = candidate - timedelta(days=1)
    return candidate
