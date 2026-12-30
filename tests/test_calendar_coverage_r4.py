"""R4 independent coverage acceptance; works with or without exchange_calendars."""
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import daxia.trading_calendar as tc


def expect_unknown(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except tc.CalendarCoverageError:
        return
    raise AssertionError("Unverified weekday must raise CalendarCoverageError")


def exercise_notice():
    # All dates independently transcribed as exact closed ranges from annual notices.
    closures = {
        2024: ("01-01/01-01", "02-09/02-17", "04-04/04-06", "05-01/05-05", "06-10/06-10", "09-15/09-17", "10-01/10-07"),
        2025: ("01-01/01-01", "01-28/02-04", "04-04/04-06", "05-01/05-05", "05-31/06-02", "10-01/10-08"),
        2026: ("01-01/01-03", "02-15/02-23", "04-04/04-06", "05-01/05-05", "06-19/06-21", "09-25/09-27", "10-01/10-07"),
        2027: ("01-01/01-03", "02-05/02-13", "04-03/04-05", "05-01/05-05", "06-09/06-09", "09-15/09-15", "10-01/10-07"),
    }
    for year, ranges in closures.items():
        holidays = set()
        for interval in ranges:
            a, b = (date.fromisoformat(f"{year}-{x}") for x in interval.split("/"))
            holidays.update(a + timedelta(days=i) for i in range((b-a).days + 1))
        day = date(year, 1, 1)
        while day.year == year:
            expected = day.weekday() < 5 and day not in holidays
            assert tc.is_trading_day("CN", day) is expected, day
            day += timedelta(days=1)
    assert tc.next_trading_day("CN", "2026-12-31") == date(2027, 1, 4)
    assert tc.last_trading_day_on_or_before("CN", "2027-01-01") == date(2026, 12, 31)
    assert tc.last_completed_trading_date("CN", datetime(2027, 1, 4, 6, 59, tzinfo=timezone.utc)) == date(2026, 12, 31)
    assert tc.last_completed_trading_date("CN", datetime(2027, 1, 4, 7, 0, tzinfo=timezone.utc)) == date(2027, 1, 4)
    assert tc.next_trading_day("CN", "2027-02-04") == date(2027, 2, 15)
    assert tc.next_trading_day("CN", "2027-09-30") == date(2027, 10, 8)
    return "1461 complete day classifications and year boundary/holiday/close-time traversal"


class FakeCalendar:
    first_session = pd.Timestamp("2025-01-02", tz="UTC")
    last_session = pd.Timestamp("2026-12-31", tz="UTC")
    def is_session(self, ts):
        return True  # Deliberately incorrect on known holidays


class BrokenCalendar(FakeCalendar):
    def is_session(self, ts):
        raise RuntimeError("broken backend")


def test_no_backend():
    with patch.object(tc, "_load_exchange_calendar", return_value=None):
        print("PASS offline:", exercise_notice())
        status = tc.calendar_status("CN", as_of="2027-01-01")
        assert status["backend"] == "builtin_cn_annual_notices"
        assert status["official_calendar_loaded"] and len(status["official_notice_sources"]) == 2
        assert status["coverage_end"] == "2027-12-31" and status["warning"] is None
        for market, day in [("CN", "2028-01-03"), ("CN", "2023-12-29"), ("HK", "2027-01-04")]:
            expect_unknown(tc.is_trading_day, market, day)
            status = tc.calendar_status(market, holidays={date(2026, 1, 1)}, as_of=day)
            assert status["official_calendar_loaded"] is False and status["warning"]
        assert tc.is_trading_day("CN", "2028-01-01") is False
        expect_unknown(tc.next_trading_day, "CN", "2027-12-31")
        # A named custom closure may exclude that day, not certify its neighbours.
        assert tc.is_trading_day("CN", "2028-01-03", holidays={"2028-01-03"}) is False
        expect_unknown(tc.is_trading_day, "CN", "2028-01-04", holidays={"2028-01-03"})
        assert tc.is_trading_day("CN", "2027-01-04", holidays={"2027-01-04"}) is False
        st = tc.calendar_status("US", as_of="2027-01-04")
        assert st["backend"] == "builtin_nyse_rules" and st["warning"]
        assert tc.is_trading_day("US", "2027-01-01") is False
    print("PASS offline status, unknown coverage, custom exclusions, US compatibility")


def test_mismatched_backends():
    with patch.object(tc, "_load_exchange_calendar", return_value=FakeCalendar()):
        assert not tc.is_trading_day("CN", "2026-10-01")
        assert tc.is_trading_day("CN", "2026-10-08")
        assert not tc.is_trading_day("CN", "2027-01-01")
        assert tc.calendar_status("CN", as_of="2027-01-01")["backend_covers_date"] is False
        assert tc.calendar_status("CN", as_of="2026-10-08")["backend_covers_date"] is True
        expect_unknown(tc.is_trading_day, "CN", "2028-01-03")
    with patch.object(tc, "_load_exchange_calendar", return_value=BrokenCalendar()):
        assert tc.is_trading_day("CN", "2026-10-08")
        assert tc.calendar_status("CN", as_of="2026-10-08")["backend"] == "builtin_cn_annual_notices"
        expect_unknown(tc.is_trading_day, "CN", "2023-12-29")
    print("PASS stale, tz-aware and failing backend mismatch cases")


def test_runtime_backend():
    real = tc._load_exchange_calendar("XSHG")
    if real is None:
        print("SKIP actual backend: exchange_calendars unavailable; forced-offline tests passed")
        return
    print("Actual backend sessions:", real.first_session, real.last_session)
    print("PASS installed backend:", exercise_notice())


if __name__ == "__main__":
    test_no_backend()
    test_mismatched_backends()
    test_runtime_backend()
