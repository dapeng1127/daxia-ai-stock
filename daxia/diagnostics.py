from __future__ import annotations

import importlib
import json
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path


def _tzdata_probe():
    """Test bundled IANA data without the host operating system's zoneinfo."""
    import zoneinfo
    original = zoneinfo.TZPATH
    try:
        zoneinfo.reset_tzpath([])
        expected = {
            "Asia/Shanghai": (8, 8),
            "America/New_York": (-5, -4),
            "Asia/Hong_Kong": (8, 8),
        }
        out = {}
        for zone, offsets in expected.items():
            tz = zoneinfo.ZoneInfo.no_cache(zone)
            actual = tuple(int(datetime(2027, m, 15, 12, tzinfo=tz).utcoffset().total_seconds() // 3600) for m in (1, 7))
            if actual != offsets:
                raise RuntimeError(f"{zone}: expected offsets {offsets}, got {actual}")
            out[zone] = actual
        return {"forced_package_tzdata": True, "utc_offset_hours": out}
    finally:
        zoneinfo.reset_tzpath(original)


def _mini_racer_probe():
    """An import alone does not prove the V8 native binary can be loaded."""
    from py_mini_racer import py_mini_racer
    ctx = py_mini_racer.MiniRacer()
    try:
        result = ctx.eval("1+1")
        if result != 2:
            raise RuntimeError(f"Unexpected evaluator result: {result!r}")
        return {"local_arithmetic_result": result, "network_used": False}
    finally:
        close = getattr(ctx, "close", None)
        if callable(close):
            close()


def _calendar_probe():
    """Require actual A-share holiday coverage and basic US session semantics."""
    import exchange_calendars as xcals
    from daxia.trading_calendar import calendar_status, is_trading_day, session_close_time
    expected = {
        ("CN", "2027-01-01"): False,
        ("CN", "2027-01-04"): True,
        ("CN", "2027-02-05"): False,
        ("CN", "2027-02-15"): True,
        ("CN", "2027-10-01"): False,
        ("CN", "2027-10-08"): True,
        ("US", "2026-11-26"): False,
        ("US", "2026-11-27"): True,
    }
    dates = {}
    for (market, day), want in expected.items():
        got = is_trading_day(market, day)
        if got is not want:
            raise RuntimeError(f"{market} {day}: expected trading={want}, got {got}")
        dates[f"{market} {day}"] = got
    close = session_close_time("US", "2026-11-27").strftime("%H:%M")
    if close != "13:00":
        raise RuntimeError(f"US early close expected 13:00, got {close}")
    return {"dates": dates, "us_early_close": close,
            "cn_backend": calendar_status("CN", as_of="2027-01-04"),
            "xshg_library_last_session": str(xcals.get_calendar("XSHG").last_session.date())}


def run_self_test() -> int:
    """Import native providers from the actual frozen executable and persist a report."""
    checks = [
        "numpy", "pandas", "curl_cffi", "curl_cffi.requests", "curl_cffi.curl",
        "yfinance", "akshare", "daxia.market_data", "daxia.market_fetch",
        "daxia.scanner", "daxia.alerts", "daxia.observer",
        "exchange_calendars", "tzdata", "py_mini_racer", "daxia.trading_calendar",
    ]
    results = []
    for name in checks:
        try:
            importlib.import_module(name)
            results.append({"module": name, "ok": True})
        except Exception as exc:
            results.append({
                "module": name, "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc(),
            })
    for name, probe in (("runtime.tzdata", _tzdata_probe),
                        ("runtime.mini_racer", _mini_racer_probe),
                        ("runtime.trading_calendar", _calendar_probe)):
        try:
            results.append({"module": name, "ok": True, "details": probe()})
        except Exception as exc:
            results.append({"module": name, "ok": False,
                            "error": f"{type(exc).__name__}: {exc}",
                            "traceback": traceback.format_exc()})
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "python": sys.version,
        "frozen": bool(getattr(sys, "frozen", False)),
        "executable": sys.executable,
        "meipass": getattr(sys, "_MEIPASS", None),
        "checks": results,
        "ok": all(item["ok"] for item in results),
    }
    base = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "DaxiaAI"
    base.mkdir(parents=True, exist_ok=True)
    (base / "self_test_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 0 if report["ok"] else 2
