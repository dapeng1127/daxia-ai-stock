import json, sys
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia.trading_calendar import (
    calendar_status,
    is_trading_day,
    last_completed_trading_date,
    next_trading_day,
    session_close_time,
    us_nyse_early_closes,
    us_nyse_holidays,
)

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def test_cn_close_1500_and_calendar_warning():
    assert session_close_time("CN", "2026-06-15", cfg=CFG).strftime("%H:%M") == "15:00"
    # 2026-06-15 06:59 UTC = 14:59 CST (intraday)
    assert last_completed_trading_date("CN", datetime(2026, 6, 15, 6, 59, tzinfo=timezone.utc), cfg=CFG).isoformat() == "2026-06-12"
    # 2026-06-15 07:00 UTC = 15:00 CST (closed)
    assert last_completed_trading_date("CN", datetime(2026, 6, 15, 7, 0, tzinfo=timezone.utc), cfg=CFG).isoformat() == "2026-06-15"
    # CN custom holiday fixture (not equating weekends to all holidays)
    hols = {"2026-10-01", "2026-10-02", "2026-10-05", "2026-10-06", "2026-10-07"}
    assert is_trading_day("CN", "2026-10-01", holidays=hols, cfg=CFG) is False
    assert next_trading_day("CN", "2026-09-30", holidays=hols, cfg=CFG).isoformat() == "2026-10-08"
    # Without holiday file or exchange_calendars, status warns honestly
    st = calendar_status("CN", cfg=CFG)
    if st["backend"] == "builtin_weekend_plus_custom_holidays":
        assert st["warning"] is not None
    print("PASS: test_cn_close_1500_and_calendar_warning")


def test_us_close_1600_dst_and_nyse_holidays():
    # Winter EST (UTC-5): 2026-01-15 20:59 UTC = 15:59 EST (intraday); 21:00 UTC = 16:00 EST (closed)
    assert last_completed_trading_date("US", datetime(2026, 1, 15, 20, 59, tzinfo=timezone.utc), cfg=CFG).isoformat() == "2026-01-14"
    assert last_completed_trading_date("US", datetime(2026, 1, 15, 21, 0, tzinfo=timezone.utc), cfg=CFG).isoformat() == "2026-01-15"
    # Summer EDT (UTC-4): 2026-07-15 19:59 UTC = 15:59 EDT (intraday); 20:00 UTC = 16:00 EDT (closed)
    assert last_completed_trading_date("US", datetime(2026, 7, 15, 19, 59, tzinfo=timezone.utc), cfg=CFG).isoformat() == "2026-07-14"
    assert last_completed_trading_date("US", datetime(2026, 7, 15, 20, 0, tzinfo=timezone.utc), cfg=CFG).isoformat() == "2026-07-15"

    # Key 2026 NYSE holidays verified via algorithmic rules
    h2026 = us_nyse_holidays(2026)
    expected_2026 = {
        date(2026, 1, 1),   # New Year's Day
        date(2026, 1, 19),  # MLK Day (3rd Mon Jan)
        date(2026, 2, 16),  # Presidents' Day (3rd Mon Feb)
        date(2026, 4, 3),   # Good Friday (Easter 2026-04-05)
        date(2026, 5, 25),  # Memorial Day (last Mon May)
        date(2026, 6, 19),  # Juneteenth
        date(2026, 7, 3),   # Independence Day observed (July 4 is Sat)
        date(2026, 9, 7),   # Labor Day (1st Mon Sep)
        date(2026, 11, 26), # Thanksgiving (4th Thu Nov)
        date(2026, 12, 25), # Christmas Day
    }
    assert expected_2026.issubset(h2026), f"Missing holidays: {expected_2026 - h2026}"
    assert is_trading_day("US", "2026-04-03", cfg=CFG) is False
    assert is_trading_day("US", "2026-07-03", cfg=CFG) is False
    assert is_trading_day("US", "2026-12-25", cfg=CFG) is False

    # Early close 13:00 ET: Black Friday 2026-11-27 & Christmas Eve 2026-12-24
    ec2026 = us_nyse_early_closes(2026)
    assert date(2026, 11, 27) in ec2026
    assert date(2026, 12, 24) in ec2026
    assert session_close_time("US", "2026-11-27", cfg=CFG).strftime("%H:%M") == "13:00"
    assert session_close_time("US", "2026-12-24", cfg=CFG).strftime("%H:%M") == "13:00"
    # On 2026-12-24 18:00 UTC = 13:00 EST (early close done!)
    assert last_completed_trading_date("US", datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc), cfg=CFG).isoformat() == "2026-12-24"
    # On 2026-12-24 17:59 UTC = 12:59 EST (still open!)
    assert last_completed_trading_date("US", datetime(2026, 12, 24, 17, 59, tzinfo=timezone.utc), cfg=CFG).isoformat() == "2026-12-23"
    print("PASS: test_us_close_1600_dst_and_nyse_holidays")


if __name__ == "__main__":
    test_cn_close_1500_and_calendar_warning()
    test_us_close_1600_dst_and_nyse_holidays()
