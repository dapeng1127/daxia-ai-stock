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
           * CN (XSHG): official SSE/SZSE annual notices (2024–2027) supplement
             the backend. Explicit custom holidays only exclude named days.
           * CN/HK: an uncovered weekday raises CalendarCoverageError instead
             of fabricating a trading session. calendar_status exposes coverage.
           * US rule fallback lacks extraordinary-closure coverage.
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


# Annual exchange closure notices, inclusive calendar-date intervals; weekends
# remain closed even when designated as make-up workdays by other authorities.
# 2024: SSE/SZSE 2023-12-26; 2025: SSE/SZSE 2024-12-23.
# 2026: SSE 2025-12-22, SZSE 2025-12-22.
# 2027: SSE 2026-12-24, SZSE 2026-12-23 (深证会〔2026〕492号).
# These establish scheduled SSE/SZSE holidays only; extraordinary notices can
# be represented by the existing custom-holiday exclusions or backend.
CN_ANNUAL_NOTICE_SOURCES: dict[int, tuple[str, ...]] = {
    2024: (
        "https://www.sse.com.cn/disclosure/announcement/general/c/c_20231226_5733939.shtml",
        "https://www.szse.cn/disclosure/notice/t20231226_605108.html",
    ),
    2025: (
        "https://www.sse.com.cn/disclosure/announcement/general/c/c_20241223_10767108.shtml",
        "https://www.szse.cn/disclosure/notice/t20241223_611283.html",
    ),
    2026: (
        "https://big5.sse.com.cn/site/cht/www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml",
        "https://www.szse.cn/disclosure/notice/t20251222_618087.html",
    ),
    2027: (
        "https://www.sse.com.cn/disclosure/dealinstruc/closed/c/c_20261224_10842072.shtml",
        "https://www.szse.cn/disclosure/notice/general/t20261223_624535.html",
    ),
}
_CN_CLOSURE_INTERVALS = {
    2024: ((1, 1, 1), (2, 9, 17), (4, 4, 6), (5, 1, 5),
           (6, 10, 10), (9, 15, 17), (10, 1, 7)),
    2025: ((1, 1, 1), (1, 28, 31), (2, 1, 4), (4, 4, 6),
           (5, 1, 5), (5, 31, 31), (6, 1, 2), (10, 1, 8)),
    2026: ((1, 1, 3), (2, 15, 23), (4, 4, 6), (5, 1, 5),
           (6, 19, 21), (9, 25, 27), (10, 1, 7)),
    2027: ((1, 1, 3), (2, 5, 13), (4, 3, 5), (5, 1, 5),
           (6, 9, 9), (9, 15, 15), (10, 1, 7)),
}


class CalendarCoverageError(ValueError):
    """The requested weekday cannot safely be classified with available data."""


def _annual_cn_holiday(day: date) -> bool:
    return any(month == day.month and first <= day.day <= last
               for month, first, last in _CN_CLOSURE_INTERVALS.get(day.year, ()))


def _backend_bounds(xcal) -> tuple[date, date] | None:
    """Compare calendar dates, including backends exposing tz-aware sessions."""
    if xcal is None:
        return None
    try:
        first, last = _to_date(xcal.first_session), _to_date(xcal.last_session)
        if type(first) is not date or type(last) is not date or first > last:
            return None
        return first, last
    except Exception:
        return None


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
    *,
    as_of: date | datetime | pd.Timestamp | str | None = None,
) -> dict[str, Any]:
    """Report the coverage of a requested day, defaulting to market-local today."""
    m = str(market).strip().upper()
    if m not in MARKET_SPECS:
        raise ValueError(f"Unsupported market: {market!r}")
    spec = MARKET_SPECS[m]
    day = _to_date(as_of) if as_of is not None else datetime.now(ZoneInfo(spec["timezone"])).date()
    xcal = _load_exchange_calendar(spec["exchange_code"])
    bounds = _backend_bounds(xcal)
    cfg_hols = load_holidays_from_config(m, cfg) | _normalize_holiday_set(holidays)
    backend_covers = bool(bounds and bounds[0] <= day <= bounds[1])
    notice_covers = m == "CN" and day.year in _CN_CLOSURE_INTERVALS
    result = {
        "market": m,
        "as_of": day.isoformat(),
        "backend_session_start": bounds[0].isoformat() if bounds else None,
        "backend_session_end": bounds[1].isoformat() if bounds else None,
        "backend_covers_date": backend_covers,
        "custom_holidays_count": len(cfg_hols),
        "official_notice_sources": list(CN_ANNUAL_NOTICE_SOURCES.get(day.year, ())) if notice_covers else [],
        "coverage_start": None,
        "coverage_end": None,
        "warning": None,
    }
    backend_usable = backend_covers
    if backend_covers:
        try:
            xcal.is_session(pd.Timestamp(day))
        except Exception:
            backend_usable = False

    if backend_usable:
        result.update(
            backend=f"exchange_calendars:{spec['exchange_code']}",
            official_calendar_loaded=True,
            coverage_start=bounds[0].isoformat(), coverage_end=bounds[1].isoformat(),
        )
    elif notice_covers:
        result.update(
            backend="builtin_cn_annual_notices",
            official_calendar_loaded=True,
            coverage_start=date(min(_CN_CLOSURE_INTERVALS), 1, 1).isoformat(),
            coverage_end=date(max(_CN_CLOSURE_INTERVALS), 12, 31).isoformat(),
        )
    elif m == "US":
        result.update(
            backend="builtin_nyse_rules", official_calendar_loaded=False,
            warning="US exchange calendar unavailable for this date; standard NYSE rules only, extraordinary closures not verified.",
        )
    else:
        result.update(
            backend="builtin_weekend_plus_custom_holidays", official_calendar_loaded=False,
            warning=f"{m} calendar coverage missing for {day.isoformat()}; uncovered weekdays cannot be classified. Install/update exchange_calendars.",
        )
    return result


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

    # Official published closures override a stale or inconsistent backend.
    if m == "CN" and _annual_cn_holiday(day):
        return False
    if day.weekday() >= 5:
        return False

    xcal = _load_exchange_calendar(MARKET_SPECS[m]["exchange_code"])
    bounds = _backend_bounds(xcal)
    if bounds and bounds[0] <= day <= bounds[1]:
        try:
            return bool(xcal.is_session(pd.Timestamp(day)))
        except Exception:
            # Trust the documented annual schedule if available, not weekdays.
            pass

    if m == "CN" and day.year in _CN_CLOSURE_INTERVALS:
        return True
    if m == "US":
        # Preserve the established statutory/rule-based offline fallback.
        return day not in us_nyse_holidays(day.year)
    raise CalendarCoverageError(
        f"{m} trading calendar has no verified weekday coverage for {day.isoformat()}; "
        "install/update exchange_calendars before confirming trading dates."
    )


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
