"""Scheduled 100-symbol live batch check for CN and US providers.

This is intentionally a real provider test, not a mocked unit test. It checks
provider fetch, OHLC validity, CSV normalization and SQLite persistence.
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from daxia.market_data import connect, import_csv
from daxia.market_fetch import (
    _fetch_cn, _fetch_yahoo, discover_and_register_symbols, _symbols
)

TARGET = 100
MIN_BARS = 100
START = (date.today() - timedelta(days=550)).strftime("%Y-%m-%d")
PAUSE_SECONDS = 2.0


def main() -> int:
    with TemporaryDirectory() as tmp:
        db = str(Path(tmp) / "batch.sqlite3")
        results = {}
        for market in ("CN", "US"):
            discovery = discover_and_register_symbols(market, db)
            candidates = [s for m, s, _ in _symbols(db) if m == market]
            sample = candidates[:TARGET]
            if len(sample) < TARGET:
                raise RuntimeError(f"{market}: only {len(sample)} symbols discovered")
            successes = failures = persisted = 0
            errors = []
            for index, symbol in enumerate(sample, 1):
                try:
                    frame = (_fetch_cn(symbol, START) if market == "CN"
                             else _fetch_yahoo("US", symbol, START))
                    if frame is None or frame.empty:
                        raise ValueError("empty history")
                    numeric = frame[["open", "high", "low", "close"]].apply(
                        pd.to_numeric, errors="coerce"
                    )
                    valid = int(numeric.notna().all(axis=1).sum())
                    if valid < MIN_BARS:
                        raise ValueError(f"only {valid} valid bars")
                    csv_path = Path(tmp) / f"{market}_{symbol}.csv"
                    frame.to_csv(csv_path, index=False, encoding="utf-8-sig")
                    stats, rejected = import_csv(csv_path, db)
                    if stats["inserted"] + stats["replaced"] <= 0 or not rejected.empty:
                        raise ValueError(
                            f"database import failed: {stats}; rejected={len(rejected)}"
                        )
                    successes += 1
                    persisted += stats["inserted"] + stats["replaced"]
                    print(f"PASS {market} {symbol}: {valid} bars persisted")
                except Exception as exc:
                    failures += 1
                    errors.append(f"{symbol}: {type(exc).__name__}: {exc}")
                    print(f"FAIL {market} {symbol}: {type(exc).__name__}: {exc}")
                if index < len(sample):
                    time.sleep(PAUSE_SECONDS)
            con = connect(db)
            db_symbols = con.execute(
                "SELECT COUNT(DISTINCT symbol) FROM daily_bars WHERE market=?", (market,)
            ).fetchone()[0]
            con.close()
            results[market] = {
                "discovered": discovery["registered_total"],
                "tested": len(sample), "success": successes, "failed": failures,
                "persisted_rows": persisted, "symbols_in_db": db_symbols,
                "errors": errors[:10],
            }
            print(f"SUMMARY {market}: {results[market]}")
            if successes < TARGET or db_symbols < TARGET:
                print(f"FAIL {market}: batch acceptance requires {TARGET}/{TARGET}")
                return 1
        print(f"PASS BOTH MARKETS: {results}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
