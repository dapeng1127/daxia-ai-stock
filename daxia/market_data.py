from __future__ import annotations
import sqlite3
from pathlib import Path
import pandas as pd
import numpy as np
from daxia.symbol_identity import valid_cn_code, legacy_identity_gate, incoming_alias_conflict, SHORT_CODE, BAR_FIELDS, is_audit_only, AUDIT_ONLY_MESSAGE

REQUIRED = ["date", "symbol", "market", "open", "high", "low", "close", "volume"]
OPTIONAL = ["turnover", "currency", "adjustment", "source"]


def connect(db_path):
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(p)
    con.execute("""CREATE TABLE IF NOT EXISTS daily_bars(
      market TEXT NOT NULL, symbol TEXT NOT NULL, date TEXT NOT NULL,
      open REAL, high REAL, low REAL, close REAL, volume REAL,
      turnover REAL, currency TEXT, adjustment TEXT, source TEXT,
      PRIMARY KEY(market,symbol,date))""")
    con.execute("""CREATE TABLE IF NOT EXISTS import_log(
      id INTEGER PRIMARY KEY AUTOINCREMENT, imported_at TEXT DEFAULT CURRENT_TIMESTAMP,
      filename TEXT, rows_received INTEGER, rows_inserted INTEGER,
      rows_replaced INTEGER, rows_rejected INTEGER, note TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS symbol_master(
      market TEXT NOT NULL, symbol TEXT NOT NULL, company_name TEXT,
      exchange TEXT, currency TEXT, active INTEGER DEFAULT 1,
      PRIMARY KEY(market,symbol))""")
    # Add name provenance without rewriting existing historical names.
    existing = {r[1] for r in con.execute("PRAGMA table_info(symbol_master)")}
    for column in ("company_name", "name_source"):
        if column not in existing:
            try:
                con.execute(f"ALTER TABLE symbol_master ADD COLUMN {column} TEXT")
            except sqlite3.OperationalError:
                if column not in {r[1] for r in con.execute("PRAGMA table_info(symbol_master)")}:
                    raise
    con.commit()
    return con


def normalize_frame(raw):
    if raw is None or raw.empty:
        raise ValueError("CSV没有数据行，只有表头或文件为空。")
    x = raw.copy()
    x.columns = [str(c).strip().lower().replace("\ufeff", "") for c in x.columns]
    missing = [c for c in REQUIRED if c not in x.columns]
    if missing:
        raise ValueError(f"缺少必需字段: {missing}")

    for c in OPTIONAL:
        if c not in x.columns:
            x[c] = None

    # Validate text fields before converting them to strings; otherwise NaN becomes 'NAN'.
    x["date"] = pd.to_datetime(x["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    x["symbol"] = x["symbol"].where(x["symbol"].notna(), "").astype(str).str.strip().str.upper()
    x["market"] = x["market"].where(x["market"].notna(), "").astype(str).str.strip().str.upper()
    for c in ["open", "high", "low", "close", "volume", "turnover"]:
        x[c] = pd.to_numeric(x[c], errors="coerce")
    x["currency"] = x["currency"].where(
        x["currency"].notna(),
        x["market"].map({"US": "USD", "HK": "HKD", "CN": "CNY"})
    )

    reasons = pd.Series("", index=x.index, dtype="object")
    def mark(mask, reason):
        nonlocal reasons
        reasons.loc[mask & reasons.eq("")] = reason

    mark(x["date"].isna(), "日期无效")
    mark(x["symbol"].isin(["", "NAN", "NONE"]), "股票代码为空")
    mark(~x["market"].isin(["US", "HK", "CN"]), "市场必须为US/HK/CN")
    mark(x["market"].eq("CN") & ~x["symbol"].map(valid_cn_code),
         "A股代码必须为6位ASCII数字；不得猜测补零，请核对原始证券名单")
    mark(x[["open", "high", "low", "close"]].isna().any(axis=1), "OHLC价格缺失或非数字")
    mark(x[["open", "high", "low", "close"]].le(0).any(axis=1), "OHLC价格必须大于0")
    mark(x["volume"].isna() | x["volume"].lt(0), "成交量缺失或小于0")
    mark(x["high"].lt(x[["open", "low", "close"]].max(axis=1)), "最高价低于其他价格")
    mark(x["low"].gt(x[["open", "high", "close"]].min(axis=1)), "最低价高于其他价格")

    # Same-file short/exact collisions must not silently overwrite an exact code.
    short_rows = x.loc[x["market"].eq("CN") & x["symbol"].map(lambda v: bool(SHORT_CODE.fullmatch(v)))]
    if not short_rows.empty:
        exact_rows = x.loc[x["market"].eq("CN") & x["symbol"].map(valid_cn_code)]
        possible_by_key = {}
        for _, row in short_rows.iterrows():
            if pd.notna(row.date):
                possible_by_key.setdefault((row.symbol.zfill(6), row.date), []).append(
                    tuple(row[k] for k in BAR_FIELDS))
        conflicts = {row.symbol for _, row in exact_rows.iterrows()
                     if any(old != tuple(row[k] for k in BAR_FIELDS)
                            for old in possible_by_key.get((row.symbol, row.date), []))}
        mark(x["market"].eq("CN") & x["symbol"].isin(conflicts),
             "CSV内短码与六位码同日OHLC/量冲突；原始身份不可判定")
    rejected = x.loc[reasons.ne("")].copy()
    if not rejected.empty:
        rejected["reject_reason"] = reasons.loc[reasons.ne("")]
    clean = x.loc[reasons.eq("")].copy()
    clean = clean.sort_values(["market", "symbol", "date"]).drop_duplicates(
        ["market", "symbol", "date"], keep="last"
    )
    return clean, rejected


def import_csv(csv_path, db_path):
    csv_path = Path(csv_path)
    if not csv_path.exists():
        raise FileNotFoundError(f"找不到CSV文件：{csv_path}")
    # Preserve identifiers such as Shenzhen stock code 000001 before numeric conversion.
    raw = pd.read_csv(csv_path, encoding="utf-8-sig", dtype=str)
    if raw.empty:
        raise ValueError("CSV没有数据行，只有表头或文件为空。")
    clean, rejected = normalize_frame(raw)
    con = connect(db_path)
    inserted = 0
    replaced = 0
    try:
        # Gate and inserts form one transaction; no concurrent short/exact
        # import can slip in between inspection and update.
        con.execute("BEGIN IMMEDIATE")
        if is_audit_only(con):
            raise ValueError(AUDIT_ONLY_MESSAGE + "；禁止CSV导入")
        blocked, aliases = legacy_identity_gate(con)
        blocked_rows = []
        # Determine all conflicts up front; if one incoming day conflicts,
        # reject *every* incoming row for this security before any write.
        for _, r in clean.loc[clean["market"].eq("CN")].iterrows():
            reason = incoming_alias_conflict(con, r, aliases)
            if reason:
                blocked[(r.market, r.symbol)] = reason
        for _, r in clean.iterrows():
            if (r.market, r.symbol) in blocked:
                blocked_rows.append({**r.to_dict(), "reject_reason": blocked[(r.market, r.symbol)]})
                continue
            key = (r.market, r.symbol, r.date)
            old = con.execute(
                "SELECT 1 FROM daily_bars WHERE market=? AND symbol=? AND date=?", key
            ).fetchone()
            vals = tuple(None if pd.isna(r[c]) else r[c] for c in [
                "market", "symbol", "date", "open", "high", "low", "close", "volume",
                "turnover", "currency", "adjustment", "source"
            ])
            con.execute("""INSERT INTO daily_bars
              (market,symbol,date,open,high,low,close,volume,turnover,currency,adjustment,source)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
              ON CONFLICT(market,symbol,date) DO UPDATE SET
              open=excluded.open,high=excluded.high,low=excluded.low,close=excluded.close,
              volume=excluded.volume,turnover=excluded.turnover,currency=excluded.currency,
              adjustment=excluded.adjustment,source=excluded.source""", vals)
            if old:
                replaced += 1
            else:
                inserted += 1
            con.execute("""INSERT INTO symbol_master(market,symbol,currency)
              VALUES(?,?,?) ON CONFLICT(market,symbol) DO UPDATE SET currency=excluded.currency""",
              (r.market, r.symbol, r.currency))
        if blocked_rows:
            rejected = pd.concat([rejected, pd.DataFrame(blocked_rows)], ignore_index=True)
        con.execute("""INSERT INTO import_log(filename,rows_received,rows_inserted,rows_replaced,rows_rejected,note)
          VALUES(?,?,?,?,?,?)""",
          (csv_path.name, len(raw), inserted, replaced, len(rejected), "CSV导入"))
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    return {
        "received": len(raw),
        "inserted": inserted,
        "replaced": replaced,
        "rejected": len(rejected)
    }, rejected


def load_daily(db_path, market=None, symbol=None, *, include_quarantined=False):
    con = connect(db_path)
    q = "SELECT * FROM daily_bars WHERE 1=1"
    args = []
    if market:
        q += " AND market=?"
        args.append(market.upper())
    if symbol:
        q += " AND symbol=?"
        args.append(symbol.upper())
    q += " ORDER BY market,symbol,date"
    try:
        # The raw rows are retained on disk. Scanner and ordinary coverage see
        # only identity-eligible observations; archives can request all rows.
        con.execute("BEGIN")
        blocked, _ = legacy_identity_gate(con) if not include_quarantined else ({}, {})
        x = pd.read_sql_query(q, con, params=args)
    finally:
        con.close()
    if blocked and not x.empty:
        keep = [(m, s) not in blocked for m, s in zip(x["market"], x["symbol"])]
        x = x.loc[keep].reset_index(drop=True)
    if not x.empty:
        x["date"] = pd.to_datetime(x.date)
    return x


def resample_ohlcv(daily, rule):
    if daily.empty:
        return daily.copy()
    z = daily.set_index("date")
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    if "turnover" in z.columns:
        agg["turnover"] = "sum"
    out = z.resample(rule, label="right", closed="right").agg(agg).dropna(subset=["close"]).reset_index()
    return out


def build_periodic_bars(daily):
    if daily.empty:
        return pd.DataFrame(), pd.DataFrame()
    w = resample_ohlcv(daily, "W-FRI")
    q = resample_ohlcv(daily, "QE")
    return w, q


def coverage_report(db_path):
    x = load_daily(db_path)
    if x.empty:
        return pd.DataFrame(columns=["market", "symbol", "bars", "first_date", "last_date", "last_close", "currency"])
    return x.groupby(["market", "symbol"]).agg(
        bars=("date", "size"), first_date=("date", "min"), last_date=("date", "max"),
        last_close=("close", "last"), currency=("currency", "last")
    ).reset_index()


def export_market(db_path, outdir="output"):
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    # Raw archive remains lossless; aggregated/coverage outputs use the gate.
    raw = load_daily(db_path, include_quarantined=True)
    raw.to_csv(out / "normalized_daily_bars.csv", index=False, encoding="utf-8-sig")
    x = load_daily(db_path)
    coverage_report(db_path).to_csv(out / "coverage_report.csv", index=False, encoding="utf-8-sig")
    periodic = []
    for (market, symbol), group in x.groupby(["market", "symbol"]):
        weekly, quarterly = build_periodic_bars(group)
        for timeframe, frame in [("W", weekly), ("Q", quarterly)]:
            if not frame.empty:
                frame.insert(0, "timeframe", timeframe)
                frame.insert(0, "symbol", symbol)
                frame.insert(0, "market", market)
                periodic.append(frame)
    if periodic:
        pd.concat(periodic, ignore_index=True).to_csv(
            out / "weekly_quarterly_bars.csv", index=False, encoding="utf-8-sig"
        )
    return x, coverage_report(db_path)


def identity_catalog(db_path):
    """Exact-key names and a derived, non-destructive quality gate."""
    if not Path(db_path).exists():
        return {}, {}
    con = connect(db_path)
    try:
        con.execute("BEGIN")
        blocked, _ = legacy_identity_gate(con)
        names = {}
        for market, symbol, name, source in con.execute(
                "SELECT market,symbol,company_name,name_source FROM symbol_master"):
            if isinstance(name, str) and name.strip() and name.strip().lower() not in {"nan", "none", "<na>"}:
                names[(market, symbol)] = (name.strip(), source or "历史目录（来源未记录）")
        return names, blocked
    finally:
        con.close()
