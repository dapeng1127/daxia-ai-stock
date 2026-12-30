"""Multi-timeframe OHLCV resampling with trading-calendar & intraday guards.

Supports: D (daily), W (weekly, W-FRI), M (monthly), Q (quarterly), Y (yearly).
Compatible with both pandas >= 2.2 ("ME", "QE", "YE") and pandas 2.0/2.1 ("M", "Q", "Y").
Delegates session-close, DST, early-close, and holiday checks to `daxia.trading_calendar`.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any
import pandas as pd

from daxia.trading_calendar import (
    last_completed_trading_date as _cal_last_completed,
    last_trading_day_on_or_before,
)


def _pandas_freq(timeframe: str) -> str:
    tf = str(timeframe).strip().upper()
    major, minor = (int(x) for x in pd.__version__.split(".")[:2])
    new_aliases = (major, minor) >= (2, 2)
    if tf == "D":
        return "D"
    if tf == "W":
        return "W-FRI"
    if tf == "M":
        return "ME" if new_aliases else "M"
    if tf == "Q":
        return "QE" if new_aliases else "Q"
    if tf == "Y":
        return "YE" if new_aliases else "Y"
    raise ValueError(f"Unsupported timeframe: {timeframe!r}. Expected D/W/M/Q/Y.")


def last_completed_trading_date(
    market: str,
    now_utc: datetime | None = None,
    holidays: set[str | date] | None = None,
    cfg: dict[str, Any] | None = None,
) -> date:
    """Backward-compatible wrapper delegating to `daxia.trading_calendar`."""
    return _cal_last_completed(market, now_utc=now_utc, holidays=holidays, cfg=cfg)


def _is_period_confirmed(
    period_end: pd.Timestamp,
    cutoff_date: date,
    timeframe: str,
    market: str | None = None,
    holidays: set[str | date] | None = None,
    cfg: dict[str, Any] | None = None,
) -> bool:
    """Return True iff the last trading session in the period <= `cutoff_date`."""
    tf = timeframe.upper()
    pe = period_end.date()
    if tf == "D":
        return pe <= cutoff_date
    if market:
        last_trade_day = last_trading_day_on_or_before(market, pe, holidays=holidays, cfg=cfg)
    else:
        holiday_set = {str(d)[:10] for d in (holidays or set())}
        last_trade_day = pe
        while last_trade_day.weekday() >= 5 or last_trade_day.isoformat() in holiday_set:
            last_trade_day = last_trade_day - pd.Timedelta(days=1)
            if isinstance(last_trade_day, pd.Timestamp):
                last_trade_day = last_trade_day.date()
    return last_trade_day <= cutoff_date


def resample_timeframe(
    daily: pd.DataFrame,
    timeframe: str,
    asof: str | pd.Timestamp | None = None,
    market: str | None = None,
    now_utc: datetime | None = None,
    holidays: set[str | date] | None = None,
    cfg: dict[str, Any] | None = None,
) -> pd.DataFrame:
    """Resample daily OHLCV into D/W/M/Q/Y bars and tag `is_confirmed` / `status`.

    Anti-lookahead guarantee:
      - Daily rows strictly after `cutoff_date` are excluded BEFORE resampling.
      - When `market` + `now_utc` are provided, `cutoff_date` is clamped to the
        latest strictly-closed trading session in the market's local timezone
        (CN 15:00 CST, US 16:00 ET DST-aware, US early-close 13:00 ET).
    """
    tf = str(timeframe).strip().upper()
    cols = ["date", "open", "high", "low", "close", "volume", "timeframe", "is_confirmed", "status"]
    if daily is None or daily.empty:
        return pd.DataFrame(columns=cols)

    df = daily.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)

    if asof is not None:
        cutoff_date = pd.Timestamp(asof).date()
    elif market is not None and now_utc is not None:
        cutoff_date = _cal_last_completed(market, now_utc=now_utc, holidays=holidays, cfg=cfg)
    else:
        cutoff_date = df["date"].max().date()

    if asof is not None and market is not None and now_utc is not None:
        completed = _cal_last_completed(market, now_utc=now_utc, holidays=holidays, cfg=cfg)
        cutoff_date = min(cutoff_date, completed)

    cutoff_ts = pd.Timestamp(cutoff_date)
    df = df[df["date"] <= cutoff_ts].copy()
    if df.empty:
        return pd.DataFrame(columns=cols)

    if tf == "D":
        out = df[["date", "open", "high", "low", "close", "volume"]].copy()
        if "turnover" in df.columns:
            out["turnover"] = df["turnover"].values
        out["timeframe"] = "D"
        out["is_confirmed"] = out["date"].dt.date <= cutoff_date
        out["status"] = out["is_confirmed"].map(lambda x: "CONFIRMED" if x else "FORMING")
        return out.reset_index(drop=True)

    rule = _pandas_freq(tf)
    agg = {
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
        "volume": "sum",
    }
    if "turnover" in df.columns:
        agg["turnover"] = "sum"

    z = df.set_index("date")
    out = z.resample(rule, label="right", closed="right").agg(agg).dropna(subset=["close"]).reset_index()
    out["timeframe"] = tf
    out["is_confirmed"] = [
        _is_period_confirmed(
            pd.Timestamp(d), cutoff_date, tf, market=market, holidays=holidays, cfg=cfg
        )
        for d in out["date"]
    ]
    out["status"] = out["is_confirmed"].map(lambda x: "CONFIRMED" if x else "FORMING")
    return out.reset_index(drop=True)
