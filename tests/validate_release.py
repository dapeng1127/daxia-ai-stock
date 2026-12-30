import sys
import json
import sqlite3
import tempfile
from pathlib import Path
import py_compile
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
modules = [
    ROOT / "main.py",
    ROOT / "daxia" / "market_data.py",
    ROOT / "daxia" / "scanner.py",
    ROOT / "daxia" / "alerts.py",
    ROOT / "daxia" / "observer.py",
    ROOT / "daxia" / "desktop.py",
    ROOT / "daxia" / "market_fetch.py",
    ROOT / "daxia" / "fundamentals_fetch.py",
]
for module in modules:
    py_compile.compile(str(module), doraise=True)

required = [
    ROOT / "config.json",
    ROOT / "VERSION",
    ROOT / "installer" / "daxia_ai.spec",
    ROOT / "installer" / "daxia_ai.iss",
    ROOT / ".github" / "workflows" / "windows-installer.yml",
    ROOT / "行情数据模板.csv",
    ROOT / "基本面数据模板.csv",
]
missing = [str(path.relative_to(ROOT)) for path in required if not path.exists()]
if missing:
    raise SystemExit("缺少发布文件: " + ", ".join(missing))

# Regression test: a valid standard CSV must import rows, while an empty template must fail clearly.
sys.path.insert(0, str(ROOT))
from daxia.market_data import import_csv

with tempfile.TemporaryDirectory() as tmp:
    tmp_path = Path(tmp)
    db_path = tmp_path / "market.sqlite3"
    sample = tmp_path / "sample.csv"
    pd.DataFrame([{
        "date": "2026-01-02", "symbol": "AAPL", "market": "US",
        "open": 250, "high": 252, "low": 248, "close": 251,
        "volume": 1000000, "turnover": 251000000, "currency": "USD"
    }]).to_csv(sample, index=False, encoding="utf-8-sig")
    stats, rejected = import_csv(sample, str(db_path))
    assert stats["received"] == 1 and stats["inserted"] == 1 and stats["rejected"] == 0
    assert rejected.empty

    empty_csv = tmp_path / "empty.csv"
    pd.DataFrame(columns=[
        "date", "symbol", "market", "open", "high", "low", "close", "volume"
    ]).to_csv(empty_csv, index=False, encoding="utf-8-sig")
    try:
        import_csv(empty_csv, str(db_path))
    except ValueError as exc:
        assert "没有数据行" in str(exc)
    else:
        raise AssertionError("空CSV应当被拒绝并给出明确错误")

print("Release source and CSV import validation passed.")
# Native HTTP backend smoke tests: catch missing curl_cffi extension/DLLs before packaging.
import curl_cffi
from curl_cffi import requests as curl_requests
assert hasattr(curl_requests, "get")
import yfinance
import akshare
print("Native provider import smoke tests passed.")



# Regression test: automatic updater must fail safely without a seeded symbol universe.
from daxia.market_data import connect
from daxia.market_fetch import update_existing_symbols

with tempfile.TemporaryDirectory() as tmp:
    db_path = Path(tmp) / "empty.sqlite3"
    con = connect(db_path)
    con.close()
    result = update_existing_symbols(str(db_path))
    assert result["symbols"] == 0
    assert result["updated_symbols"] == 0
    assert "股票名单为空" in result["message"]
    assert not result["errors"]

# Desktop integration and packaging must include the updater and its providers.
desktop_source = (ROOT / "daxia" / "desktop.py").read_text(encoding="utf-8")
spec_source = (ROOT / "installer" / "daxia_ai.spec").read_text(encoding="utf-8")
assert all(label in desktop_source for label in ["A股", "美股"])
assert '"HK": "港股"' not in desktop_source
assert "更新{market_label}行情" in desktop_source
assert "update_existing_symbols" in desktop_source
assert "发现{market_label}股票" in desktop_source
market_fetch_source = (ROOT / "daxia" / "market_fetch.py").read_text(encoding="utf-8")
assert "discover_and_register_symbols" in market_fetch_source
fundamentals_source = (ROOT / "daxia" / "fundamentals_fetch.py").read_text(encoding="utf-8")
assert "fetch_us_fundamentals" in fundamentals_source
assert "data.sec.gov/api/xbrl/companyfacts" in fundamentals_source
assert "command=fetch_us_fundamentals" not in desktop_source  # hidden in technical-only beta; prevents callback binding before definition
assert "contact_email" in fundamentals_source
assert "nasdaqtrader.com/dynamic/SymDir" in market_fetch_source
assert "stock_info_a_code_name" in market_fetch_source
assert "stock_hk_spot_em" in market_fetch_source
assert "扫描{market_label}" in desktop_source
assert "market_filter=market_code" in desktop_source
scanner_source = (ROOT / "daxia" / "scanner.py").read_text(encoding="utf-8")
assert "market_filter=None" in scanner_source
assert 'daily.market.astype(str).str.upper()==market_filter' in scanner_source
assert '"yfinance", "akshare"' in spec_source

# Offline unit tests for the three market symbol-list normalizers.
from daxia.market_fetch import _normalize_symbol_list

cn = _normalize_symbol_list("CN", pd.DataFrame([{"代码": "600000", "名称": "浦发银行"}]))
hk = _normalize_symbol_list("HK", pd.DataFrame([{"代码": "00700", "名称": "腾讯控股"}]))
us = _normalize_symbol_list("US", pd.DataFrame([{"symbol": "AAPL", "name": "Apple Inc."}]))
assert cn == [("CN", "600000", "浦发银行", "CNY")]
assert hk == [("HK", "00700", "腾讯控股", "HKD")]
assert us == [("US", "AAPL", "Apple Inc.", "USD")]


# Fundamentals growth must compare with the same quarter in the prior year.
from daxia.scanner import latest_fundamental
fund_rows = pd.DataFrame([
    {"market":"US","symbol":"TEST","report_period":"2024Q1","filing_date":"2024-05-01","revenue":100,"net_income":10,"operating_income":15,"operating_cash_flow":12},
    {"market":"US","symbol":"TEST","report_period":"2024Q4","filing_date":"2025-02-01","revenue":180,"net_income":20,"operating_income":25,"operating_cash_flow":22},
    {"market":"US","symbol":"TEST","report_period":"2025Q1","filing_date":"2025-05-01","revenue":125,"net_income":15,"operating_income":18,"operating_cash_flow":14},
])
fund_cfg = {"fundamentals":{"minimum_revenue_yoy":0,"minimum_net_income_yoy":0,
    "require_operating_income_positive":True,"require_operating_cash_flow_positive":False}}
fund_result = latest_fundamental(fund_rows,"US","TEST",pd.Timestamp("2025-06-01"),fund_cfg)
assert fund_result["fundamental_pass"] is True
assert abs(fund_result["revenue_growth"] - 0.25) < 1e-9
assert abs(fund_result["net_income_growth"] - 0.5) < 1e-9

# Offline SEC parser regression: keep latest filed discrete quarter, exclude annual and YTD totals.
from daxia.fundamentals_fetch import parse_companyfacts
fake_sec = {"facts":{"us-gaap":{
 "Revenues":{"units":{"USD":[
  {"form":"10-Q","start":"2025-01-01","end":"2025-03-31","filed":"2025-05-01","val":100},
  {"form":"10-Q","start":"2025-01-01","end":"2025-03-31","filed":"2025-05-15","val":105},
  {"form":"10-Q","start":"2025-01-01","end":"2025-06-30","filed":"2025-08-01","val":240},
  {"form":"10-K","start":"2025-01-01","end":"2025-12-31","filed":"2026-02-01","val":500}
 ]}},
 "NetIncomeLoss":{"units":{"USD":[{"form":"10-Q","start":"2025-01-01","end":"2025-03-31","filed":"2025-05-01","val":20}]}},
 "OperatingIncomeLoss":{"units":{"USD":[{"form":"10-Q","start":"2025-01-01","end":"2025-03-31","filed":"2025-05-01","val":25}]}},
 "NetCashProvidedByUsedInOperatingActivities":{"units":{"USD":[{"form":"10-Q","start":"2025-01-01","end":"2025-03-31","filed":"2025-05-01","val":30}]}},
 "Assets":{"units":{"USD":[{"form":"10-Q","end":"2025-03-31","filed":"2025-05-01","val":500}]}}
}}}
sec_rows = parse_companyfacts("320193","AAPL",fake_sec)
assert len(sec_rows) == 1 and sec_rows[0]["report_period"] == "2025Q1"
assert sec_rows[0]["revenue"] == 105 and sec_rows[0]["total_assets"] == 500
assert sec_rows[0]["filing_date"] == "2025-05-15"
assert sec_rows[0]["currency"] == "USD" and sec_rows[0]["source"] == "SEC CompanyFacts (US-GAAP)"

assert 'text="基本面数据"' in desktop_source
assert 'fundamentals_path = user_data / "fundamentals.csv"' in desktop_source
assert "缺少去年同期报告" in scanner_source

# UI regression: dedicated fundamentals workspace must be present in the desktop client.
assert 'text="基本面数据"' in desktop_source
assert "fundamentals_tree" in desktop_source and "fundamentals_path" in desktop_source
# A missing prior-year quarter must fail closed rather than use the immediately previous quarter.
missing_yoy = latest_fundamental(fund_rows[fund_rows.report_period != "2024Q1"], "US", "TEST", pd.Timestamp("2025-06-01"), fund_cfg)
assert missing_yoy["fundamental_pass"] is False
assert "缺少去年同期报告" in missing_yoy["fundamental_reason"]

print("Automatic market updater integration validation passed.")


# Fast-edition regression: scanning must not require a fundamentals CSV.
from daxia.market_data import connect, import_csv
from daxia.scanner import scan_market
from daxia.alerts import score_row
from daxia.observer import classify
with tempfile.TemporaryDirectory() as tmp:
    db_path = Path(tmp) / "technical_only.sqlite3"
    dates = pd.bdate_range("2025-01-01", periods=160)
    close = [50 + i * 0.08 + (i % 7) * 0.03 for i in range(len(dates))]
    sample = pd.DataFrame({
        "date": dates.strftime("%Y-%m-%d"), "symbol": "600001", "market": "CN",
        "open": close, "high": [v * 1.01 for v in close],
        "low": [v * 0.99 for v in close], "close": close,
        "volume": 1000000, "turnover": [v * 1000000 for v in close],
        "currency": "CNY"
    })
    csv_path = Path(tmp) / "bars.csv"
    sample.to_csv(csv_path, index=False, encoding="utf-8-sig")
    import_csv(csv_path, str(db_path))
    fast_cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    fast_cfg["scan"]["require_fundamental_pass"] = False
    fast_cfg["scan"]["require_liquidity_pass"] = False
    fast_cfg["scan"]["require_quarterly_proxy"] = False
    fast_cfg["scan"]["require_weekly_buy_signal"] = False
    result = scan_market(str(db_path), fast_cfg, str(Path(tmp) / "no_fundamentals.csv"))
    assert len(result) == 1
    assert bool(result.iloc[0]["final_pass"]) is True
    assert "fundamental_pass" not in str(result.iloc[0]["failed_checks"])

technical_row = {"fundamental_pass": False, "liquidity_pass": True,
                 "quarterly_proxy_pass": False, "weekly_dual_setup": True,
                 "weekly_buy_pass": True}
fast_alert_cfg = {"alerts":{"score_weights":{"fundamental":0,"liquidity":25,
    "quarterly":10,"weekly_setup":25,"weekly_buy":40},"watch_threshold_score":40}}
score, status, parts = score_row(technical_row, fast_alert_cfg)
assert score == 90 and status == "TECHNICAL_SIGNAL"
assert classify({**technical_row,"score":score},{"observation_pool":{"near_buy_score":70,"watch_score":40}}) == "TECHNICAL_SIGNAL"


# Market updater robustness: Yahoo class-share ticker normalization and retry transient provider errors.
from daxia.market_fetch import _yahoo_symbol, update_existing_symbols
assert _yahoo_symbol("US", "BRK.B") == "BRK-B"
assert _yahoo_symbol("HK", "700") == "0700.HK"
with tempfile.TemporaryDirectory() as tmp:
    retry_db = Path(tmp) / "retry.sqlite3"
    con = sqlite3.connect(retry_db)
    con.execute("CREATE TABLE IF NOT EXISTS symbol_master(market TEXT,symbol TEXT,currency TEXT,active INTEGER DEFAULT 1,PRIMARY KEY(market,symbol))")
    con.execute("INSERT INTO symbol_master(market,symbol,currency,active) VALUES('CN','600000','CNY',1)")
    con.commit()
    con.close()
    import daxia.market_fetch as market_fetch_module
    original_fetch_cn = market_fetch_module._fetch_cn
    calls = {"count": 0}
    def flaky_fetch_cn(symbol, start):
        calls["count"] += 1
        if calls["count"] < 3:
            raise TimeoutError("temporary provider timeout")
        return pd.DataFrame([{
            "date":"2026-01-02","symbol":symbol,"market":"CN",
            "open":10,"high":11,"low":9,"close":10.5,
            "volume":1000,"turnover":10500,"currency":"CNY"
        }])
    market_fetch_module._fetch_cn = flaky_fetch_cn
    try:
        update_result = update_existing_symbols(str(retry_db), pause_seconds=0)
    finally:
        market_fetch_module._fetch_cn = original_fetch_cn
    assert calls["count"] == 3
    assert update_result["updated_symbols"] == 1
    assert update_result["retried_symbols"] == 2
    assert not update_result["errors"]


# Weekly technical signals must ignore the still-forming current W-FRI candle.
from daxia.scanner import latest_completed_weekly
weekly_sample = pd.DataFrame({
    "date": pd.to_datetime(["2026-12-11","2026-12-18","2026-12-25"]),
    "close": [10,11,12]
})
completed = latest_completed_weekly(weekly_sample, pd.Timestamp("2026-12-22"))
assert completed.date.tolist() == [pd.Timestamp("2026-12-11"), pd.Timestamp("2026-12-18")]
completed_friday = latest_completed_weekly(weekly_sample, pd.Timestamp("2026-12-25"))
assert completed_friday.date.tolist() == weekly_sample.date.tolist()


# Release self-test and frozen-package safeguards.
from daxia.diagnostics import run_self_test
assert callable(run_self_test)
main_source = (ROOT / "main.py").read_text(encoding="utf-8")
assert '"--self-test"' in main_source
spec_source = (ROOT / "installer" / "daxia_ai.spec").read_text(encoding="utf-8")
assert "rthook_dll_paths.py" in spec_source and "upx=False" in spec_source
build_source = (ROOT / "installer" / "build_windows.bat").read_text(encoding="utf-8")
assert "DaxiaAI.exe --self-test" in build_source


# Coverage report must distinguish discovered symbols from symbols with usable price history.
from daxia.market_fetch import market_data_health
with tempfile.TemporaryDirectory() as tmp:
    health_db = Path(tmp) / "health.sqlite3"
    con = connect(health_db)
    con.execute("INSERT INTO symbol_master(market,symbol,company_name,currency,active) VALUES('CN','600000','浦发银行','CNY',1)")
    con.execute("INSERT INTO symbol_master(market,symbol,company_name,currency,active) VALUES('CN','000001','平安银行','CNY',1)")
    con.commit()
    con.close()
    sample_bars = Path(tmp) / "health_bars.csv"
    pd.DataFrame([{
        "date": d, "symbol": "600000", "market": "CN", "open": 10,
        "high": 11, "low": 9, "close": 10.5, "volume": 1000,
        "currency": "CNY"
    } for d in pd.bdate_range("2026-01-01", periods=105).strftime("%Y-%m-%d")]).to_csv(sample_bars,index=False)
    import_csv(sample_bars,str(health_db))
    health = market_data_health(str(health_db),"CN",100)
    assert health["listed_symbols"] == 2
    assert health["symbols_with_data"] == 1
    assert health["symbols_with_minimum_history"] == 1
    assert health["symbols_without_data"] == 1
    assert health["total_daily_bars"] == 105


# First-time history bootstrap is bounded but long enough for technical indicators;
# incremental updates overlap the last stored date to repair recent corrections.
from datetime import date
from daxia.market_fetch import _history_start
assert _history_start(None, today=date(2026, 12, 22)) == "2025-06-20"
assert _history_start("2026-12-18", today=date(2026, 12, 22), lookback_days=7) == "2026-12-11"


# End-to-end offline batch test: 100 CN + 100 US symbols, history coverage,
# technical scan, observation-pool persistence and CSV export.
from daxia.market_fetch import market_data_health
from daxia.scanner import scan_market
from daxia.observer import update_pool, get_pool, export_pool

with tempfile.TemporaryDirectory() as tmp:
    batch_db = Path(tmp) / "batch.sqlite3"
    pool_db = Path(tmp) / "pool.sqlite3"
    export_dir = Path(tmp) / "exports"
    con = connect(batch_db)
    for market, prefix, currency in [("CN", "60", "CNY"), ("US", "US", "USD")]:
        for n in range(100):
            symbol = (f"{600000+n:06d}" if market == "CN" else f"TEST{n:03d}")
            con.execute(
                "INSERT INTO symbol_master(market,symbol,company_name,currency,active) VALUES(?,?,?,?,1)",
                (market, symbol, f"Test {symbol}", currency)
            )
    con.commit()
    con.close()

    dates = pd.bdate_range("2025-01-01", periods=160)
    def mock_cn(symbol, start):
        base = 10.0 + (int(symbol[-2:]) / 100.0)
        values = [base + i * 0.02 + (i % 5) * 0.01 for i in range(len(dates))]
        return pd.DataFrame({
            "date": dates.strftime("%Y-%m-%d"), "symbol": symbol, "market": "CN",
            "open": values, "high": [v*1.01 for v in values],
            "low": [v*0.99 for v in values], "close": values,
            "volume": 1000000, "turnover": [v*1000000 for v in values], "currency": "CNY"
        })
    def mock_yahoo(market, symbol, start):
        base = 100.0 + (int(symbol[-3:]) / 10.0)
        values = [base + i * 0.03 + (i % 7) * 0.02 for i in range(len(dates))]
        return pd.DataFrame({
            "date": dates.strftime("%Y-%m-%d"), "symbol": symbol, "market": market,
            "open": values, "high": [v*1.01 for v in values],
            "low": [v*0.99 for v in values], "close": values,
            "volume": 2000000, "turnover": None, "currency": "USD"
        })

    import daxia.market_fetch as fetch_module
    original_cn, original_yahoo = fetch_module._fetch_cn, fetch_module._fetch_yahoo
    fetch_module._fetch_cn, fetch_module._fetch_yahoo = mock_cn, mock_yahoo
    try:
        cn_result = update_existing_symbols(str(batch_db), market_filter="CN", pause_seconds=0)
        us_result = update_existing_symbols(str(batch_db), market_filter="US", pause_seconds=0)
    finally:
        fetch_module._fetch_cn, fetch_module._fetch_yahoo = original_cn, original_yahoo

    assert cn_result["symbols"] == 100 and cn_result["updated_symbols"] == 100
    assert us_result["symbols"] == 100 and us_result["updated_symbols"] == 100
    assert not cn_result["errors"] and not us_result["errors"]
    assert cn_result["rows_inserted"] == 16000
    assert us_result["rows_inserted"] == 16000

    cn_health = market_data_health(str(batch_db), "CN", 100)
    us_health = market_data_health(str(batch_db), "US", 100)
    assert cn_health["symbols_with_minimum_history"] == 100
    assert us_health["symbols_with_minimum_history"] == 100
    assert cn_health["total_daily_bars"] == 16000
    assert us_health["total_daily_bars"] == 16000

    batch_cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    batch_cfg["scan"]["require_fundamental_pass"] = False
    batch_cfg["scan"]["require_liquidity_pass"] = False
    batch_cfg["scan"]["require_quarterly_proxy"] = False
    batch_cfg["scan"]["require_weekly_buy_signal"] = False
    # Keep REJECT rows in this integration fixture so persistence is tested for all 200 scanned symbols.
    batch_cfg["observation_pool"]["track_rejected"] = True
    batch_scan = scan_market(str(batch_db), batch_cfg)
    assert len(batch_scan) == 200
    assert batch_scan["final_pass"].astype(bool).all()
    pool_changes = update_pool(batch_scan, str(pool_db), batch_cfg)
    saved_pool = get_pool(str(pool_db))
    assert len(saved_pool) == 200
    exported_pool, exported_history = export_pool(str(pool_db), str(export_dir))
    assert len(exported_pool) == 200
    assert (export_dir / "observation_pool.csv").exists()
    assert (export_dir / "observation_history.csv").exists()

print("100+100 batch, 100-day coverage, technical scan, observation-pool and export integration passed.")


# Provider fallback regression (synthetic listing only; not a live-data pass).
from unittest.mock import patch
from daxia.market_fetch import discover_and_register_symbols
with tempfile.TemporaryDirectory() as tmp:
    db_path = str(Path(tmp) / "listing_fallback.sqlite3")
    codes = ([f"{i:06d}" for i in range(1, 2001)]
             + [f"{600000+i:06d}" for i in range(2000)]
             + [f"{920000+i:06d}" for i in range(100)])
    listing = pd.DataFrame({"代码": codes, "名称": [f"Fixture {i}" for i in range(len(codes))]})
    with patch.object(akshare, "stock_info_a_code_name", side_effect=ConnectionError("fixture reset")), \
         patch.object(akshare, "stock_zh_a_spot_em", return_value=listing):
        discovery = discover_and_register_symbols(db_path, "CN")
    assert discovery["registered_total"] == 4100
    assert "fallback" in discovery["source"]
    con = connect(db_path)
    try:
        assert con.execute("SELECT COUNT(*) FROM symbol_master WHERE symbol='000001'").fetchone()[0] == 1
    finally:
        con.close()
print("A-share listing fallback regression passed (synthetic fixture only).")

with tempfile.TemporaryDirectory() as tmp:
    db_path = str(Path(tmp) / "sina_listing.sqlite3")
    prefixed = listing.copy()
    prefixed["代码"] = prefixed["代码"].map(lambda s: ("sh" if s.startswith("6") else "bj" if s.startswith("92") else "sz") + s)
    with patch.object(akshare, "stock_info_a_code_name", return_value=listing.iloc[:100]), \
         patch.object(akshare, "stock_zh_a_spot_em", side_effect=ConnectionError("fixture reset")), \
         patch.object(akshare, "stock_zh_a_spot_sina", return_value=prefixed, create=True):
        discovery = discover_and_register_symbols(db_path, "CN")
    assert discovery["registered_total"] == 4100 and "Sina" in discovery["source"]
    con = connect(db_path)
    try:
        assert con.execute("SELECT COUNT(*) FROM symbol_master WHERE symbol IN ('000001','600000','920000')").fetchone()[0] == 3
    finally:
        con.close()
print("Independent Sina listing and incomplete-list rejection regression passed.")


# US directory lists non-equities as well. Test the stock-only selection without
# pretending these mock directory entries are live quotes.
from io import BytesIO
with tempfile.TemporaryDirectory() as tmp:
    db_path = str(Path(tmp) / "us_stock_types.sqlite3")
    directory = (
        "Nasdaq Symbol|Security Name|ETF|Test Issue\n"
        "AAPL|Apple Inc. - Common Stock|N|N\n"
        "BRK.B|Berkshire Hathaway - Class B Common Stock|N|N\n"
        "BABA|Alibaba Group - American Depositary Shares|N|N\n"
        "AAA|Sample bond ETF|Y|N\n"
        "AAC+|Sample - Warrants|N|N\n"
        "AAC=|Sample - Units|N|N\n"
        "AAC.U|Sample - Units consisting of Common Stock and Warrants|N|N\n"
        "AAC.W|Sample - Warrants to purchase Common Stock|N|N\n"
        "ABR-D|Sample - Preferred Stock|N|N\n"
        "TEST|Test - Common Stock|N|Y\n"
    ).encode()
    # Nasdaq-traded file includes canonical Symbol even if vendor suffix field differs.
    nasdaq_traded = (
        "Nasdaq Traded|Symbol|Security Name|ETF|Test Issue|NASDAQ Symbol\n"
        "Y|MSFT|Microsoft Corporation - Common Stock|N|N|\n"
        "Y|AAPL|Apple Inc. - Common Stock|N|N|AAPL\n"
    ).encode()
    with patch("urllib.request.urlopen", side_effect=[BytesIO(nasdaq_traded), BytesIO(directory)]):
        discovery = discover_and_register_symbols(db_path, "US")
    con = connect(db_path)
    try:
        assert {row[0] for row in con.execute("SELECT symbol FROM symbol_master")} == {"AAPL", "BRK.B", "BABA", "MSFT"}
    finally:
        con.close()
print("US regular-equity listing regression passed (synthetic fixture only).")


# Rate-limited Eastmoney calls must not restart per ticker in a live batch.
import daxia.market_fetch as market_fetch_module
original_cooldown = market_fetch_module._cn_eastmoney_blocked_until
try:
    market_fetch_module._cn_eastmoney_blocked_until = 0.0
    market_fetch_module._cn_em_record_failure(RuntimeError("429 rate limit"))
    assert market_fetch_module._cn_em_is_blocked()
finally:
    market_fetch_module._cn_eastmoney_blocked_until = original_cooldown
print("Eastmoney cooldown regression passed.")


# A single identical provider adjustment ratio must preserve the OHLC identity.
# This fixture cannot be used to repair or invent a missing quote.
from daxia.market_fetch import _fetch_yahoo, _completed_day_cutoff
import yfinance
raw = pd.DataFrame({"Open": [1.1, 8.0], "High": [1.1, 7.0], "Low": [1.1, 6.0],
                    "Close": [1.1, 7.5], "Adj Close": [0.99, 6.75], "Volume": [10, 20]},
                   index=pd.DatetimeIndex(["2026-01-05", "2026-01-06"], name="Date"))
with patch.object(yfinance, "Ticker") as ticker:
    ticker.return_value.history.return_value = raw
    prices = _fetch_yahoo("US", "FIXT", "2026-01-01")
    ticker.return_value.history.assert_called_once_with(start="2026-01-01", end=_completed_day_cutoff("US").isoformat(), auto_adjust=False, actions=False, raise_errors=True)
assert prices.loc[0, "open"] == prices.loc[0, "high"] == prices.loc[0, "low"] == prices.loc[0, "close"]
assert prices.loc[1, "high"] < prices.loc[1, "open"], "Do not hide inconsistent provider quotes"
print("Consistent adjustment ratio regression passed.")


# Daily scans may run while the exchange is open; an unfinished candle is not
# a completed daily bar. Verify boundaries in each exchange timezone.
from datetime import datetime, timezone
assert _completed_day_cutoff("US", datetime(2026,12,24,16,30,tzinfo=timezone.utc)).isoformat() == "2026-12-24"
assert _completed_day_cutoff("US", datetime(2026,12,24,21,15,tzinfo=timezone.utc)).isoformat() == "2026-12-25"
assert _completed_day_cutoff("CN", datetime(2026,12,24,6,55,tzinfo=timezone.utc)).isoformat() == "2026-12-24"
assert _completed_day_cutoff("CN", datetime(2026,12,24,7,15,tzinfo=timezone.utc)).isoformat() == "2026-12-25"
print("Completed session cutoff regression passed.")
