"""Read-only multi-symbol live data checks for A-share and US providers.

Checks a small liquid sample over a ~550-calendar-day window and requires at least
100 daily bars per symbol. This is a provider smoke test, not a full-universe test.
"""
from __future__ import annotations

import os
import sys
import traceback
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from daxia.market_fetch import _fetch_cn, _fetch_yahoo

MINIMUM_BARS = 100
START = (date.today() - timedelta(days=550)).strftime("%Y-%m-%d")
SAMPLES = [
    ("CN", "600000", lambda symbol: _fetch_cn(symbol, START)),
    ("CN", "000001", lambda symbol: _fetch_cn(symbol, START)),
    ("CN", "300750", lambda symbol: _fetch_cn(symbol, START)),
    ("US", "AAPL", lambda symbol: _fetch_yahoo("US", symbol, START)),
    ("US", "MSFT", lambda symbol: _fetch_yahoo("US", symbol, START)),
    ("US", "NVDA", lambda symbol: _fetch_yahoo("US", symbol, START)),
]


def check(market: str, symbol: str, fetch) -> dict:
    label = f"{market} / {symbol}"
    try:
        frame = fetch(symbol)
        if frame is None or frame.empty:
            raise RuntimeError("provider returned no daily bars")
        required = {"date", "symbol", "market", "open", "high", "low", "close", "volume"}
        missing = required.difference(frame.columns)
        if missing:
            raise RuntimeError(f"missing columns: {sorted(missing)}")
        numeric = frame[["open", "high", "low", "close"]].apply(pd.to_numeric, errors="coerce")
        valid = int(numeric.notna().all(axis=1).sum())
        if valid < MINIMUM_BARS:
            raise RuntimeError(f"only {valid} valid daily bars; need at least {MINIMUM_BARS}")
        return {"market": market, "symbol": symbol, "ok": True, "rows": len(frame),
                "valid_ohlc_rows": valid, "first_date": str(frame["date"].min()),
                "last_date": str(frame["date"].max())}
    except Exception as exc:
        return {"market": market, "symbol": symbol, "ok": False,
                "error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()}


results = [check(market, symbol, fetch) for market, symbol, fetch in SAMPLES]
for item in results:
    if item["ok"]:
        print(f"PASS {item['market']} {item['symbol']}: {item['valid_ohlc_rows']} bars "
              f"({item['first_date']}..{item['last_date']})")
    else:
        print(f"FAIL {item['market']} {item['symbol']}: {item['error']}")
        print(item["traceback"])

summary = os.getenv("GITHUB_STEP_SUMMARY")
if summary:
    with open(summary, "a", encoding="utf-8") as handle:
        handle.write("## Multi-symbol live market data test\n\n")
        handle.write("| Market | Symbol | Status | Valid bars | Latest date |\n|---|---|---:|---:|---|\n")
        for item in results:
            handle.write(f"| {item['market']} | {item['symbol']} | "
                         f"{'PASS' if item['ok'] else 'FAIL'} | "
                         f"{item.get('valid_ohlc_rows', 0)} | {item.get('last_date', '—')} |\n")

raise SystemExit(0 if all(item["ok"] for item in results) else 1)
