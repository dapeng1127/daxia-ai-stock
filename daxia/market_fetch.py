from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import tempfile
import time

import pandas as pd

from daxia.market_data import connect, import_csv


def _symbols(db_path: str) -> list[tuple[str, str, str | None]]:
    con = connect(db_path)
    try:
        rows = con.execute(
            "SELECT market, symbol, MAX(currency) FROM symbol_master "
            "WHERE active=1 GROUP BY market, symbol ORDER BY market, symbol"
        ).fetchall()
        return [(str(m).upper(), str(s).upper(), c) for m, s, c in rows]
    finally:
        con.close()


def _last_date(db_path: str, market: str, symbol: str) -> str | None:
    con = connect(db_path)
    try:
        row = con.execute(
            "SELECT MAX(date) FROM daily_bars WHERE market=? AND symbol=?",
            (market, symbol),
        ).fetchone()
        return row[0] if row and row[0] else None
    finally:
        con.close()


def _yahoo_symbol(market: str, symbol: str) -> str:
    if market == "HK":
        return f"{symbol.zfill(4)}.HK"
    return symbol


def _fetch_yahoo(market: str, symbol: str, start: str) -> pd.DataFrame:
    import yfinance as yf

    ticker = yf.Ticker(_yahoo_symbol(market, symbol))
    frame = ticker.history(start=start, auto_adjust=True, actions=False, raise_errors=True)
    if frame is None or frame.empty:
        return pd.DataFrame()
    frame = frame.reset_index()
    date_col = "Date" if "Date" in frame.columns else "Datetime"
    out = pd.DataFrame({
        "date": pd.to_datetime(frame[date_col]).dt.strftime("%Y-%m-%d"),
        "symbol": symbol,
        "market": market,
        "open": frame["Open"],
        "high": frame["High"],
        "low": frame["Low"],
        "close": frame["Close"],
        "volume": frame["Volume"],
        "turnover": None,
        "currency": "USD" if market == "US" else "HKD",
        "adjustment": "auto_adjusted",
        "source": "Yahoo Finance via yfinance",
    })
    return out


def _fetch_cn(symbol: str, start: str) -> pd.DataFrame:
    import akshare as ak

    frame = ak.stock_zh_a_hist_em(
        symbol=symbol,
        period="daily",
        start_date=start.replace("-", ""),
        end_date=date.today().strftime("%Y%m%d"),
        adjust="qfq",
    )
    if frame is None or frame.empty:
        return pd.DataFrame()
    rename = {
        "日期": "date", "开盘": "open", "收盘": "close",
        "最高": "high", "最低": "low", "成交量": "volume",
        "成交额": "turnover",
    }
    frame = frame.rename(columns=rename)
    required = ["date", "open", "high", "low", "close", "volume"]
    if any(c not in frame.columns for c in required):
        raise ValueError(f"A股行情字段不完整：{symbol}")
    return pd.DataFrame({
        "date": pd.to_datetime(frame["date"]).dt.strftime("%Y-%m-%d"),
        "symbol": symbol,
        "market": "CN",
        "open": frame["open"],
        "high": frame["high"],
        "low": frame["low"],
        "close": frame["close"],
        "volume": frame["volume"],
        "turnover": frame["turnover"] if "turnover" in frame else None,
        "currency": "CNY",
        "adjustment": "qfq",
        "source": "Eastmoney via AKShare",
    })


def update_existing_symbols(db_path: str, lookback_days: int = 7, pause_seconds: float = 0.4, market_filter: str | None = None) -> dict:
    """
    Incrementally update symbols already present in symbol_master.
    It intentionally does not claim to discover the complete global listed universe.
    """
    symbols = _symbols(db_path)
    if market_filter:
        market_filter = market_filter.strip().upper()
        if market_filter not in {"CN", "US", "HK"}:
            raise ValueError("市场筛选仅支持 CN/US/HK")
        symbols = [item for item in symbols if item[0] == market_filter]
    if not symbols:
        return {
            "symbols": 0, "updated_symbols": 0, "rows_inserted": 0,
            "rows_replaced": 0, "errors": [],
            "message": (f"{market_filter}市场没有已导入的股票名单。请先导入对应市场的行情CSV，再更新。" if market_filter else "股票名单为空。请先导入一份含股票代码的行情CSV，建立观察名单后再自动更新。"),
        }

    totals = {"symbols": len(symbols), "updated_symbols": 0, "rows_inserted": 0,
              "rows_replaced": 0, "errors": []}
    for market, symbol, _currency in symbols:
        try:
            last = _last_date(db_path, market, symbol)
            start = (pd.Timestamp(last) - pd.Timedelta(days=lookback_days)).strftime("%Y-%m-%d") if last else "2010-01-01"
            if market == "CN":
                frame = _fetch_cn(symbol, start)
            elif market in {"US", "HK"}:
                frame = _fetch_yahoo(market, symbol, start)
            else:
                raise ValueError(f"不支持的市场：{market}")
            if frame.empty:
                totals["errors"].append(f"{market}:{symbol} 未返回行情")
                continue
            with tempfile.NamedTemporaryFile("w", suffix=".csv", encoding="utf-8-sig",
                                             newline="", delete=False) as tmp:
                temp_path = Path(tmp.name)
            try:
                frame.to_csv(temp_path, index=False, encoding="utf-8-sig")
                stats, rejected = import_csv(temp_path, db_path)
            finally:
                temp_path.unlink(missing_ok=True)
            totals["rows_inserted"] += stats["inserted"]
            totals["rows_replaced"] += stats["replaced"]
            if stats["inserted"] or stats["replaced"]:
                totals["updated_symbols"] += 1
            if stats["rejected"]:
                totals["errors"].append(
                    f"{market}:{symbol} 有 {stats['rejected']} 行未通过校验"
                )
        except Exception as exc:
            totals["errors"].append(f"{market}:{symbol}：{type(exc).__name__}: {exc}")
        time.sleep(pause_seconds)

    totals["message"] = (
        f"检查 {totals['symbols']} 只股票；更新 {totals['updated_symbols']} 只；"
        f"新增 {totals['rows_inserted']} 条；覆盖修正 {totals['rows_replaced']} 条；"
        f"异常 {len(totals['errors'])} 项。"
    )
    return totals
