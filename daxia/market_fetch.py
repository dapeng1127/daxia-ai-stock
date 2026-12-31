from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Callable
import tempfile
import time
import math
import re

import pandas as pd

from daxia.market_data import connect, import_csv
from daxia.symbol_identity import legacy_identity_gate, is_audit_only, AUDIT_ONLY_MESSAGE


# Honor Eastmoney's advised cooldown rather than retrying the same
# rate-limited endpoint for every ticker in a hundred-symbol batch.
_cn_eastmoney_blocked_until = 0.0

def _cn_em_is_blocked():
    return time.monotonic() < _cn_eastmoney_blocked_until

def _cn_em_record_failure(error):
    global _cn_eastmoney_blocked_until
    message = str(error).lower()
    if any(token in message for token in (
        "rate limit", "too many requests", "429", "限流", "请求过于频繁",
    )):
        _cn_eastmoney_blocked_until = max(_cn_eastmoney_blocked_until, time.monotonic() + 45 * 60)


# Yahoo's US/HK history routes share one provider cooldown. Store it in
# the existing local market DB so clicking again or restarting is not a bypass.
# 45 minutes is our conservative minimum, not a vendor guarantee.
_YAHOO_COOLDOWN_SECONDS = 45 * 60


def _is_explicit_rate_limit(error):
    message = str(error).lower()
    return (type(error).__name__ == "YFRateLimitError"
            or any(token in message for token in (
                "rate limit", "rate-limit", "too many requests", "请求过于频繁", "限流"))
            or re.search(r"(?<![0-9])429(?![0-9])", message) is not None)


def _market_update_state(db_path, key, value=None):
    """A separate additive checkpoint table; never rewrites price or identity rows."""
    con = connect(db_path)
    try:
        con.execute("CREATE TABLE IF NOT EXISTS market_update_state "
                    "(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        if value is None:
            row = con.execute("SELECT value FROM market_update_state WHERE key=?", (key,)).fetchone()
            con.commit()
            return row[0] if row else None
        con.execute("INSERT INTO market_update_state(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
        con.commit()
    finally:
        con.close()


# Separate persisted cooldown for an unsuccessful A-share provider route:
# do not penalize a healthy Sina fallback after Eastmoney rejects a request.
# Apply only when the entire _fetch_cn fails with explicit throttling.
def _provider_state_key(market):
    return "cn_cooldown_until" if market == "CN" else "yahoo_cooldown_until"


def _record_provider_limit(db_path, market):
    _market_update_state(db_path, _provider_state_key(market),
                         time.time() + _YAHOO_COOLDOWN_SECONDS)


def _provider_cooldown_remaining(db_path, market):
    value = _market_update_state(db_path, _provider_state_key(market))
    try:
        return max(0, math.ceil(float(value) - time.time())) if value else 0
    except (ValueError, OverflowError):
        # Invalid checkpoint fails closed for a finite renewed cooldown.
        _record_provider_limit(db_path, market)
        return _YAHOO_COOLDOWN_SECONDS


def _yahoo_cooldown_remaining(db_path):
    return _provider_cooldown_remaining(db_path, "US")


def _record_yahoo_limit(db_path):
    _record_provider_limit(db_path, "US")


def _symbols(db_path: str) -> list[tuple[str, str, str | None]]:
    con = connect(db_path)
    try:
        con.execute("BEGIN")
        blocked, _ = legacy_identity_gate(con)
        rows = con.execute(
            "SELECT market, symbol, MAX(currency) FROM symbol_master "
            "WHERE active=1 GROUP BY market, symbol ORDER BY market, symbol"
        ).fetchall()
        return [(str(m).upper(), str(s).upper(), c) for m, s, c in rows if (m, s) not in blocked]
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



def _history_start(last_date: str | None, today: date | None = None,
                   lookback_days: int = 7, initial_history_days: int = 550) -> str:
    """Choose a bounded first-load window or a small incremental overlap."""
    today = today or date.today()
    if last_date:
        return (pd.Timestamp(last_date) - pd.Timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    return (today - timedelta(days=initial_history_days)).strftime("%Y-%m-%d")


def _yahoo_symbol(market: str, symbol: str) -> str:
    if market == "HK":
        return f"{symbol.zfill(4)}.HK"
    if market == "US":
        # Yahoo Finance uses hyphens for share classes (e.g. BRK-B),
        # while exchange directories commonly publish dot notation (BRK.B).
        return symbol.replace(".", "-")
    return symbol


def _completed_day_cutoff(market: str, now=None) -> date:
    """Exclusive date limit for daily bars; do not use a still-open session."""
    zone, hour = {"US": ("America/New_York", 16), "CN": ("Asia/Shanghai", 15),
                  "HK": ("Asia/Hong_Kong", 16)}[market]
    local = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(zone))
    # Conservative 15-minute buffer; early-close days may wait until regular
    # close, and weekends/holidays rely on the provider's actual calendar.
    closed = (local.hour, local.minute) >= (hour, 15)
    return local.date() + timedelta(days=int(closed))


def _fetch_yahoo(market: str, symbol: str, start: str) -> pd.DataFrame:
    import yfinance as yf

    ticker = yf.Ticker(_yahoo_symbol(market, symbol))
    cutoff = _completed_day_cutoff(market)
    frame = ticker.history(start=start, end=cutoff.isoformat(), auto_adjust=False, actions=False, raise_errors=True)
    if frame is None or frame.empty:
        return pd.DataFrame()
    # Apply the provider's adjustment ratio consistently to every OHLC field.
    # yfinance's auto_adjust substitutes Adj Close directly while multiplying
    # other prices; equal raw prices may then differ by one floating-point ULP.
    # Never substitute a missing adjusted close or repair inconsistent input.
    if "Adj Close" not in frame.columns:
        raise ValueError("Yahoo did not supply adjusted close")
    factor = frame["Adj Close"] / frame["Close"]
    factor = factor.where((factor > 0) & (factor < float("inf")) & (frame["Close"] > 0))
    frame = frame.copy()
    for column in ("Open", "High", "Low", "Close"):
        frame[column] = frame[column] * factor
    frame = frame.reset_index()
    date_col = "Date" if "Date" in frame.columns else "Datetime"
    # Guard against an upstream provider ignoring its exclusive end date.
    frame = frame.loc[pd.to_datetime(frame[date_col]).dt.date < cutoff].reset_index(drop=True)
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

    cutoff = _completed_day_cutoff("CN")
    end_date = (cutoff - timedelta(days=1)).strftime("%Y%m%d")
    primary_error = None
    frame = None
    if not _cn_em_is_blocked():
        try:
            frame = ak.stock_zh_a_hist_em(
                symbol=symbol,
                period="daily",
                start_date=start.replace("-", ""),
                end_date=end_date,
                adjust="qfq",
            )
        except Exception as exc:
            primary_error = exc
            _cn_em_record_failure(exc)
    else:
        primary_error = RuntimeError("Eastmoney cooldown active; no request sent")

    source = "Eastmoney via AKShare"
    if frame is None or frame.empty:
        # Eastmoney Push2 may temporarily rate-limit cloud IPs. Fall back to
        # Sina's daily-history endpoint rather than returning an empty result.
        try:
            prefix = ("sh" if str(symbol).startswith("6") else
                      "bj" if str(symbol).startswith(("4", "8", "92")) else "sz")
            frame = ak.stock_zh_a_hist_sina(
                symbol=f"{prefix}{symbol}",
                start_date=start.replace("-", ""),
                end_date=end_date,
                adjust="qfq",
            )
            source = "Sina via AKShare fallback"
        except Exception as fallback_error:
            if primary_error is not None:
                raise RuntimeError(
                    f"Eastmoney provider failed: {primary_error}; "
                    f"Sina fallback failed: {fallback_error}"
                ) from fallback_error
            raise

    if frame is None or frame.empty:
        return pd.DataFrame()

    # AKShare provider versions may return MultiIndex or duplicate columns.
    # Normalize them to one-dimensional Series before constructing the canonical frame.
    if isinstance(frame.columns, pd.MultiIndex):
        frame.columns = [
            next((str(part) for part in reversed(col) if str(part).strip()), "")
            for col in frame.columns.to_list()
        ]
    frame = frame.loc[:, ~pd.Index(frame.columns).duplicated(keep="first")]

    rename = {
        "日期": "date", "开盘": "open", "收盘": "close",
        "最高": "high", "最低": "low", "成交量": "volume",
        "成交额": "turnover", "amount": "turnover",
    }
    frame = frame.rename(columns=rename)
    required = ["date", "open", "high", "low", "close", "volume"]
    if any(c not in frame.columns for c in required):
        raise ValueError(f"A股行情字段不完整：{symbol}，实际字段：{list(frame.columns)}")

    def one_dimensional(column: str) -> pd.Series:
        value = frame[column]
        if isinstance(value, pd.DataFrame):
            value = value.iloc[:, 0]
        return value.reset_index(drop=True)

    observed_dates = pd.to_datetime(frame["date"], errors="coerce")
    frame = frame.loc[observed_dates.isna() | (observed_dates.dt.date < cutoff)].reset_index(drop=True)
    if frame.empty:
        return pd.DataFrame()
    dates = pd.to_datetime(one_dimensional("date"), errors="coerce")
    if dates.isna().all():
        raise ValueError(f"A股行情日期字段无法解析：{symbol}")
    return pd.DataFrame({
        "date": dates.dt.strftime("%Y-%m-%d"),
        "symbol": symbol,
        "market": "CN",
        "open": one_dimensional("open"),
        "high": one_dimensional("high"),
        "low": one_dimensional("low"),
        "close": one_dimensional("close"),
        "volume": one_dimensional("volume"),
        "turnover": one_dimensional("turnover") if "turnover" in frame else None,
        "currency": "CNY",
        "adjustment": "qfq",
        "source": source,
    })


def update_existing_symbols(db_path: str, lookback_days: int = 7, pause_seconds: float = 2.0, market_filter: str | None = None, progress_callback: Callable[[dict], None] | None = None, max_symbols: int | None = None, symbol_offset: int = 0, resume_batch: bool = False) -> dict:
    """
    Incrementally update symbols already present in symbol_master.
    It intentionally does not claim to discover the complete global listed universe.
    """
    con = connect(db_path)
    try:
        if is_audit_only(con):
            return {
                "symbols": 0, "updated_symbols": 0, "rows_inserted": 0,
                "rows_replaced": 0, "errors": [], "attempted_symbols": 0,
                "deferred_symbols": 0, "failed_symbols": 0, "retried_symbols": 0,
                "paused": False, "cooldown_seconds": 0,
                "message": AUDIT_ONLY_MESSAGE,
            }
    finally:
        con.close()
    symbols = _symbols(db_path)
    if market_filter:
        market_filter = market_filter.strip().upper()
        if market_filter not in {"CN", "US", "HK"}:
            raise ValueError("市场筛选仅支持 CN/US/HK")
        symbols = [item for item in symbols if item[0] == market_filter]
    if resume_batch:
        if not market_filter or symbol_offset or max_symbols is None or max_symbols <= 0:
            raise ValueError("分批续传需指定市场与正数批量，且不能同时指定偏移量")
        cursor_key = "cursor:" + market_filter
        cursor = _market_update_state(db_path, cursor_key)
        if cursor is not None:
            # Stable symbol keys, not numeric positions; a refreshed directory
            # cannot shift the checkpoint. At end, the next batch starts a new cycle.
            tail = [item for item in symbols if item[1] > cursor]
            if tail:
                symbols = tail
    else:
        cursor_key = None
        symbols = symbols[max(0, int(symbol_offset)):]
    if max_symbols is not None:
        symbols = symbols[:max(0, int(max_symbols))]
    if not symbols:
        return {
            "symbols": 0, "updated_symbols": 0, "rows_inserted": 0,
            "rows_replaced": 0, "errors": [], "attempted_symbols": 0,
            "deferred_symbols": 0, "failed_symbols": 0, "retried_symbols": 0,
            "paused": False, "cooldown_seconds": 0,
            "message": (f"{market_filter}市场股票名单为空。请先点击对应市场的“发现股票”建立名单，再更新行情。" if market_filter else "股票名单为空。请先点击对应市场的“发现股票”建立名单，再更新行情。"),
        }

    totals = {"symbols": len(symbols), "updated_symbols": 0, "rows_inserted": 0,
              "rows_replaced": 0, "retried_symbols": 0, "errors": [],
              "attempted_symbols": 0, "deferred_symbols": 0,
              "paused": False, "cooldown_seconds": 0, "paused_market": None}
    for index, (market, symbol, _currency) in enumerate(symbols, start=1):
        if market in {"CN", "US", "HK"}:
            remaining = _provider_cooldown_remaining(db_path, market)
            if remaining:
                totals.update(paused=True, cooldown_seconds=remaining, paused_market=market)
                break
        totals["attempted_symbols"] += 1
        limit_hit = False
        try:
            last = _last_date(db_path, market, symbol)
            start = _history_start(last, lookback_days=lookback_days)
            frame = pd.DataFrame()
            last_error = None
            for attempt in range(3):
                try:
                    if market == "CN":
                        frame = _fetch_cn(symbol, start)
                    elif market in {"US", "HK"}:
                        frame = _fetch_yahoo(market, symbol, start)
                    else:
                        raise ValueError(f"不支持的市场：{market}")
                    last_error = None
                    break
                except Exception as exc:
                    last_error = exc
                    if market in {"CN", "US", "HK"} and _is_explicit_rate_limit(exc):
                        # The fetch route failed with explicit throttling. Preserve
                        # the current symbol and stop instead of hammering the provider.
                        limit_hit = True
                        _record_provider_limit(db_path, market)
                        totals.update(paused=True, cooldown_seconds=_YAHOO_COOLDOWN_SECONDS,
                                      paused_market=market)
                        break
                    if attempt < 2:
                        totals["retried_symbols"] += 1
                        # Back off more aggressively when a provider rate-limits or resets
                        # the connection; short retries can worsen IP throttling.
                        message = str(exc).lower()
                        rate_limited = any(token in message for token in (
                            "rate limit", "too many requests", "429", "connection reset",
                            "远程主机强迫关闭", "连接被重置", "请求过于频繁",
                        ))
                        time.sleep((8.0 if rate_limited else 2.0) * (attempt + 1))
            if last_error is not None:
                raise last_error
            if frame.empty:
                totals["errors"].append(f"{market}:{symbol} 未返回行情")
            else:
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
                    reasons = rejected["reject_reason"].value_counts().to_dict() if "reject_reason" in rejected else {}
                    # Report only dates and relative discrepancies, not quote data.
                    sample = []
                    for _, row in rejected.head(5).iterrows():
                        detail = {"date": str(row.get("date")), "reason": str(row.get("reject_reason"))}
                        if detail["reason"] == "最高价低于其他价格":
                            upper = max(row["open"], row["low"], row["close"])
                            detail["relative_gap"] = float((upper - row["high"]) / upper)
                        elif detail["reason"] == "最低价高于其他价格":
                            lower = min(row["open"], row["high"], row["close"])
                            detail["relative_gap"] = float((row["low"] - lower) / lower)
                        sample.append(detail)
                    totals["errors"].append(
                        f"{market}:{symbol} 有 {stats['rejected']} 行未通过校验; 原因: {reasons}; 诊断: {sample}"
                    )
        except Exception as exc:
            totals["errors"].append(f"{market}:{symbol}：{type(exc).__name__}: {exc}")
        if cursor_key and not limit_hit:
            # Each committed or ordinary failed symbol advances a cycle; ordinary
            # failures are revisited on the next full cycle. A throttled symbol
            # remains the first candidate after the persisted pause.
            _market_update_state(db_path, cursor_key, symbol)
        if progress_callback:
            try:
                progress_callback({
                    "current": index,
                    "total": len(symbols),
                    "updated_symbols": totals["updated_symbols"],
                    "failed_symbols": len(totals["errors"]),
                    "rows_inserted": totals["rows_inserted"],
                    "rows_replaced": totals["rows_replaced"],
                    "symbol": symbol,
                    "market": market,
                })
            except Exception:
                pass
        if limit_hit:
            break
        time.sleep(pause_seconds)

    totals["deferred_symbols"] = totals["symbols"] - totals["attempted_symbols"]
    totals["failed_symbols"] = len(totals["errors"])
    totals["message"] = (
        f"本批计划 {totals['symbols']} 只；实际检查 {totals['attempted_symbols']} 只；"
        f"未检查 {totals['deferred_symbols']} 只；更新 {totals['updated_symbols']} 只；"
        f"新增 {totals['rows_inserted']} 条；覆盖修正 {totals['rows_replaced']} 条；"
        f"重试 {totals['retried_symbols']} 次；异常 {len(totals['errors'])} 项。"
    )
    if totals["paused"]:
        minutes = max(1, math.ceil(totals["cooldown_seconds"] / 60))
        provider = "A股行情供应商" if totals["paused_market"] == "CN" else "Yahoo Finance"
        totals["message"] += (f"\n{provider} 限流：本批已暂停，至少 {minutes} 分钟后再试；"
                              "未检查股票不计为失败，已写入行情保留。恢复时继续尚未检查的批次。")
    return totals



def _normalize_symbol_list(market: str, frame: pd.DataFrame) -> list[tuple[str, str, str | None, str | None]]:
    """Normalize an exchange/provider listing into (market, symbol, name, currency)."""
    if frame is None or frame.empty:
        return []
    x = frame.copy()
    x.columns = [str(c).strip().lower().replace(" ", "_") for c in x.columns]
    code_col = next((c for c in ("代码", "code", "symbol", "nasdaq_symbol", "act_symbol") if c in x.columns), None)
    name_col = next((c for c in ("名称", "name", "security_name", "company_name") if c in x.columns), None)
    if code_col is None:
        raise ValueError(f"{market}股票名单缺少代码列，实际字段：{list(x.columns)}")
    output = []
    for _, row in x.iterrows():
        symbol = str(row.get(code_col, "")).strip().upper()
        if not symbol or symbol in {"NAN", "NONE", "SYMBOL"}:
            continue
        if market == "US":
            if any(ch in symbol for ch in ("$", "^", "/", " ")):
                continue
            if symbol.endswith("W") and len(symbol) > 5:
                continue
        name = str(row.get(name_col, "")).strip() if name_col else ""
        if name in {"nan", "None"}:
            name = ""
        currency = {"CN": "CNY", "US": "USD", "HK": "HKD"}[market]
        output.append((market, symbol, name, currency))
    return output


def discover_and_register_symbols(db_path: str, market: str) -> dict:
    """
    Fetch currently listed symbols from public exchange/provider directories and
    register them in symbol_master. This discovers a symbol universe; it does not
    download prices or imply every symbol is currently tradable.
    """
    market = str(market).strip().upper()
    if market not in {"CN", "US", "HK"}:
        raise ValueError("市场筛选仅支持 CN/US/HK")
    con = connect(db_path)
    try:
        if is_audit_only(con):
            raise ValueError(AUDIT_ONLY_MESSAGE + "；禁止发现登记")
    finally:
        con.close()
    if market == "CN":
        import akshare as ak
        # A failed exchange constituent request can invalidate the aggregate.
        # Try each alternative at most once. Do not retry a rate-limited provider.
        def validate_cn_listing(frame):
            entries = _normalize_symbol_list("CN", frame)
            unique = {}
            for m, symbol, name, currency in entries:
                # Sina returns exchange-prefixed identifiers, unlike other sources.
                if symbol.startswith(("SH", "SZ", "BJ")):
                    symbol = symbol[2:]
                if len(symbol) == 6 and symbol.isdigit() and symbol.startswith(("0", "3", "6", "4", "8", "92")):
                    unique[symbol] = (m, symbol, name, currency)
            codes = list(unique)
            counts = (sum(s.startswith("6") for s in codes),
                      sum(s.startswith(("0", "3")) for s in codes),
                      sum(s.startswith(("4", "8", "92")) for s in codes))
            # Conservative sanity checks, not a claim of exact market completeness.
            # Do not silently label a partial response as whole-market discovery.
            if len(codes) < 4000 or counts[0] < 1000 or counts[1] < 1000 or counts[2] < 100:
                raise RuntimeError(f"Incomplete A-share listing: {len(codes)} valid codes; SH/SZ/BJ={counts}")
            return list(unique.values())

        errors = []
        def fetch_sina_listing():
            # AKShare 1.20.46 renamed this interface. Resolve it only when
            # needed so a missing fallback cannot break the primary call.
            method = getattr(ak, "stock_zh_a_spot_sina", None)
            if method is None:
                method = getattr(ak, "stock_zh_a_spot")
            return method()

        sources = [
            ("AKShare A-share code list", lambda: ak.stock_info_a_code_name()),
            ("Eastmoney A-share listing via AKShare (fallback)", lambda: ak.stock_zh_a_spot_em()),
            ("Sina A-share listing via AKShare (fallback)", fetch_sina_listing),
        ]
        for source, fetch in sources:
            if source.startswith("Eastmoney") and _cn_em_is_blocked():
                errors.append("Eastmoney cooldown active; no request sent")
                continue
            try:
                entries = validate_cn_listing(fetch())
                break
            except Exception as exc:
                if source.startswith("Eastmoney"):
                    _cn_em_record_failure(exc)
                errors.append(f"{source}: {exc}")
        else:
            raise RuntimeError("A-share listing failed: " + "; ".join(errors))
    elif market == "HK":
        import akshare as ak
        frame = ak.stock_hk_spot_em()
        entries = _normalize_symbol_list("HK", frame)
        source = "AKShare Hong Kong spot listing"
    else:
        from io import StringIO
        from urllib.request import Request, urlopen
        urls = [
            "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt",
            "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt",
        ]
        frames = []
        for url in urls:
            request = Request(url, headers={"User-Agent": "DaxiaAI market-universe discovery"})
            with urlopen(request, timeout=25) as response:
                frames.append(pd.read_csv(StringIO(response.read().decode("utf-8-sig")), sep="|"))
        entries = []
        for frame in frames:
            frame.columns = [str(c).strip().lower().replace(" ", "_") for c in frame.columns]
            # Nasdaq-traded file specifies Symbol as its canonical identifier.
            symbol_col = next((c for c in ("symbol", "nasdaq_symbol", "act_symbol") if c in frame.columns), None)
            name_col = next((c for c in ("security_name",) if c in frame.columns), None)
            test_col = next((c for c in ("test_issue",) if c in frame.columns), None)
            if symbol_col is None:
                continue
            if test_col:
                frame = frame[frame[test_col].astype(str).str.upper().isin(["N", "0", "FALSE"])]
            # The exchange directory contains ETFs, rights, warrants, units, and
            # preferred shares as well as ordinary equity. The stock scanner is
            # for regular equities, not every exchange-listed instrument.
            if "etf" in frame.columns:
                frame = frame[frame["etf"].astype(str).str.upper().isin(["N", "0", "FALSE"])]
            if name_col:
                security_names = frame[name_col].fillna("").astype(str)
                description = security_names.str.rsplit(" - ", n=1).str[-1]
                common = description.str.contains(
                    r"\b(?:common stock|common shares?|ordinary shares?|capital stock|"
                    r"american depositary (?:shares?|receipts?)|depositary shares? representing ordinary shares?)\b",
                    case=False, regex=True, na=False,
                )
                # A warrant/unit description can mention its underlying common
                # shares; the positive match alone must not admit that instrument.
                derivative = description.str.contains(
                    r"\b(?:warrants?|units?|rights? to (?:purchase|subscribe)|preferred (?:stock|shares?)|"
                    r"notes?|debentures?|bonds?)\b",
                    case=False, regex=True, na=False,
                )
                frame = frame[common & ~derivative]
            # Reject non-equity suffix syntax; keep genuine class tickers such as BRK.B.
            frame = frame[frame[symbol_col].astype(str).str.fullmatch(r"[A-Za-z]{1,5}(?:\.[A-Za-z])?", na=False)]
            entries.extend(_normalize_symbol_list("US", frame.rename(columns={symbol_col: "symbol", name_col: "name"} if name_col else {symbol_col: "symbol"})))
        source = "Nasdaq Trader symbol directories"

    # The provider directories can overlap. Count the retained records, unique
    # exact symbol keys and the cumulative registry separately. No automatic
    # delisting, deletion or change to existing active flags on absent keys.
    returned = len(entries)
    unique = {}
    conflicting_names = set()
    for m, symbol, name, currency in entries:
        previous = unique.get(symbol)
        if previous is not None and previous[2] and name and previous[2] != name:
            conflicting_names.add(symbol)
        if previous is None or (not previous[2] and name):
            unique[symbol] = (m, symbol, name, currency)
    entries = [(m, symbol, "" if symbol in conflicting_names else name, currency)
               for m, symbol, name, currency in unique.values()]
    con = connect(db_path)
    try:
        con.execute("BEGIN IMMEDIATE")
        before = con.execute("SELECT COUNT(*) FROM symbol_master WHERE market=?", (market,)).fetchone()[0]
        con.executemany(
            """INSERT INTO symbol_master(market,symbol,company_name,currency,name_source,active)
               VALUES(?,?,?,?,?,1)
               ON CONFLICT(market,symbol) DO UPDATE SET
                 company_name=COALESCE(NULLIF(excluded.company_name,''),symbol_master.company_name),
                 name_source=CASE WHEN NULLIF(excluded.company_name,'') IS NOT NULL
                                  THEN excluded.name_source ELSE symbol_master.name_source END,
                 currency=excluded.currency, active=1""",
            [(m, symbol, name, currency, source if name else None)
             for m, symbol, name, currency in entries],
        )
        con.commit()
        after = con.execute("SELECT COUNT(*) FROM symbol_master WHERE market=?", (market,)).fetchone()[0]
    finally:
        con.close()
    return {
        "market": market, "source": source, "discovered": returned,
        "returned_unique": len(entries), "name_conflicts": len(conflicting_names),
        "new_symbols": max(0, after - before), "registered_total": after,
        "not_returned_this_time": after - len(entries),
        "message": (f"{market}名单发现完成：本次符合筛选返回 {returned} 条，去重后 {len(entries)} 只；"
                    f"新增 {max(0, after-before)} 只，累计登记 {after} 只。\n"
                    f"累计中本次未返回 {after-len(entries)} 只（仅历史差额，未判定退市或删除）；"
                    f"目录名称冲突 {len(conflicting_names)} 只（保留原名或待核验）。\n来源：{source}。")
    }


def market_data_health(db_path: str, market: str, minimum_bars: int = 100) -> dict:
    """Return transparent coverage metrics for one market from locally stored daily bars."""
    market = str(market).strip().upper()
    con = connect(db_path)
    try:
        con.execute("BEGIN")
        blocked, _ = legacy_identity_gate(con)
        rows = con.execute(
            """SELECT s.symbol, COUNT(b.date) AS bars, MAX(b.date) AS last_date
               FROM symbol_master s
               LEFT JOIN daily_bars b ON b.market=s.market AND b.symbol=s.symbol
               WHERE s.market=? AND s.active=1
               GROUP BY s.symbol ORDER BY s.symbol""",
            (market,),
        ).fetchall()
    finally:
        con.close()
    excluded = sum(1 for symbol, _bars, _last in rows if (market, symbol) in blocked)
    rows = [r for r in rows if (market, r[0]) not in blocked]
    listed = len(rows)
    covered = sum(1 for _symbol, bars, _last in rows if int(bars or 0) >= int(minimum_bars))
    with_data = sum(1 for _symbol, bars, _last in rows if int(bars or 0) > 0)
    zero_data = listed - with_data
    latest = max((str(last) for _symbol, _bars, last in rows if last), default=None)
    return {
        "market": market,
        "listed_symbols": listed,
        "identity_excluded_symbols": excluded,
        "symbols_with_data": with_data,
        "symbols_with_minimum_history": covered,
        "symbols_without_data": zero_data,
        "minimum_bars": int(minimum_bars),
        "latest_date": latest,
        "total_daily_bars": sum(int(bars or 0) for _symbol, bars, _last in rows),
    }
