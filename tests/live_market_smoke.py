"""Scheduled, read-only smoke checks against public A-share and US daily-data providers.

This checks provider reachability and basic response shape. It does not download a
full universe, write to the user's database, or validate investment signals.
"""
from __future__ import annotations

import os
import sys
import traceback
from datetime import date, timedelta
from pathlib import Path

# Running a script from tests/ places tests/, not the repository root, on sys.path.
# Add the checkout root so the daxia namespace package is importable in CI.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd

from daxia.market_fetch import _fetch_cn, _fetch_yahoo


def check(label: str, fn) -> dict:
    try:
        frame = fn()
        if frame is None or frame.empty:
            raise RuntimeError("provider returned no daily bars")
        required = {"date", "symbol", "market", "open", "high", "low", "close", "volume"}
        missing = required.difference(frame.columns)
        if missing:
            raise RuntimeError(f"missing columns: {sorted(missing)}")
        numeric = frame[["open", "high", "low", "close"]].apply(pd.to_numeric, errors="coerce")
        valid = int(numeric.notna().all(axis=1).sum())
        if valid == 0:
            raise RuntimeError("no rows contain valid OHLC prices")
        return {
            "provider": label,
            "ok": True,
            "rows": int(len(frame)),
            "valid_ohlc_rows": valid,
            "first_date": str(frame["date"].min()),
            "last_date": str(frame["date"].max()),
            "symbol": str(frame["symbol"].iloc[0]),
        }
    except Exception as exc:
        return {
            "provider": label,
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc(),
        }


start = (date.today() - timedelta(days=45)).strftime("%Y-%m-%d")
results = [
    check("CN / AKShare / 600000", lambda: _fetch_cn("600000", start)),
    check("US / Yahoo Finance / AAPL", lambda: _fetch_yahoo("US", "AAPL", start)),
]
for result in results:
    if result["ok"]:
        print(
            f"PASS {result['provider']}: rows={result['rows']}, "
            f"valid_ohlc={result['valid_ohlc_rows']}, "
            f"dates={result['first_date']}..{result['last_date']}"
        )
    else:
        print(f"FAIL {result['provider']}: {result['error']}")
        print(result["traceback"])

summary = os.getenv("GITHUB_STEP_SUMMARY")
if summary:
    with open(summary, "a", encoding="utf-8") as handle:
        handle.write("## Live market data smoke test\n\n")
        handle.write("| Provider | Status | Rows | Latest date |\n|---|---:|---:|---|\n")
        for item in results:
            handle.write(
                f"| {item['provider']} | {'PASS' if item['ok'] else 'FAIL'} | "
                f"{item.get('rows', 0)} | {item.get('last_date', '—')} |\n"
            )

raise SystemExit(0 if all(item["ok"] for item in results) else 1)
