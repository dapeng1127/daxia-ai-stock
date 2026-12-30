import json, sys
from datetime import datetime, timezone
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia.multi_timeframe import last_completed_trading_date, resample_timeframe

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def _sample_daily():
    dates = pd.bdate_range("2024-01-01", "2026-12-31")
    return pd.DataFrame({
        "date": dates,
        "open": 10.0,
        "high": 10.5,
        "low": 9.8,
        "close": 10.2,
        "volume": 100000.0,
    })


def test_cross_month_quarter_year_and_no_lookahead():
    daily = _sample_daily()
    asof = pd.Timestamp("2026-06-15")
    for tf in ("D", "W", "M", "Q", "Y"):
        bars = resample_timeframe(daily, tf, asof=asof, cfg=CFG)
        assert not bars.empty
        if tf in ("M", "Q", "Y"):
            assert bool(bars.iloc[-1]["is_confirmed"]) is False
            assert bars.iloc[-1]["status"] == "FORMING"

    mut = daily.copy()
    mut.loc[mut["date"] > asof, ["open", "high", "low", "close"]] *= 5.0
    for tf in ("W", "M", "Q", "Y"):
        pd.testing.assert_frame_equal(
            resample_timeframe(daily, tf, asof=asof, cfg=CFG),
            resample_timeframe(mut, tf, asof=asof, cfg=CFG),
        )
    print("PASS: test_cross_month_quarter_year_and_no_lookahead")


def test_market_timezones_intraday_and_holidays():
    # 2026-12-28 06:00 UTC = 14:00 CST (CN intraday) & 01:00 EST (US prior Fri 2026-12-25 NYSE holiday)
    now_utc = datetime(2026, 12, 28, 6, 0, tzinfo=timezone.utc)
    cn_last = last_completed_trading_date("CN", now_utc=now_utc, cfg=CFG)
    assert cn_last.isoformat() == "2026-12-25"
    us_last = last_completed_trading_date("US", now_utc=now_utc, cfg=CFG)
    assert us_last.isoformat() == "2026-12-24"

    daily = _sample_daily()
    # Intraday scan on 2026-05-29 14:59 CST (CN last trading day of May is 2026-05-29 Fri, 2026-05-31 Sun)
    m_intraday = resample_timeframe(
        daily, "M", market="CN", now_utc=datetime(2026, 5, 29, 6, 59, tzinfo=timezone.utc), cfg=CFG
    )
    assert m_intraday.iloc[-1]["date"].strftime("%Y-%m-%d") == "2026-05-31"
    assert bool(m_intraday.iloc[-1]["is_confirmed"]) is False
    assert m_intraday.iloc[-1]["status"] == "FORMING"
    m_intraday_conf = m_intraday[m_intraday["is_confirmed"]]
    assert m_intraday_conf.iloc[-1]["date"].strftime("%Y-%m-%d") == "2026-04-30"

    # After 15:00 CST on 2026-05-29 Fri, May monthly bar IS confirmed
    m_closed = resample_timeframe(
        daily, "M", market="CN", now_utc=datetime(2026, 5, 29, 7, 0, tzinfo=timezone.utc), cfg=CFG
    )
    assert m_closed.iloc[-1]["date"].strftime("%Y-%m-%d") == "2026-05-31"
    assert bool(m_closed.iloc[-1]["is_confirmed"]) is True

    # On 2026-05-28 close, May bar is FORMING
    m_forming = resample_timeframe(
        daily, "M", market="CN", now_utc=datetime(2026, 5, 28, 7, 30, tzinfo=timezone.utc), cfg=CFG
    )
    assert m_forming.iloc[-1]["date"].strftime("%Y-%m-%d") == "2026-05-31"
    assert bool(m_forming.iloc[-1]["is_confirmed"]) is False
    assert m_forming.iloc[-1]["status"] == "FORMING"
    print("PASS: test_market_timezones_intraday_and_holidays")


if __name__ == "__main__":
    test_cross_month_quarter_year_and_no_lookahead()
    test_market_timezones_intraday_and_holidays()
