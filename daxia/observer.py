from __future__ import annotations
import sqlite3, json
from pathlib import Path
from typing import Any
import pandas as pd
from daxia.symbol_identity import valid_cn_code, valid_asof

SCHEMA="""
CREATE TABLE IF NOT EXISTS stock_tracking(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 market TEXT NOT NULL, symbol TEXT NOT NULL,
 first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
 current_status TEXT NOT NULL, score INTEGER NOT NULL,
 fundamental_pass INTEGER, liquidity_pass INTEGER, quarterly_pass INTEGER,
 weekly_setup INTEGER, weekly_buy INTEGER,
 last_close REAL, currency TEXT, reason TEXT,
 UNIQUE(market,symbol)
);
CREATE TABLE IF NOT EXISTS status_history(
 id INTEGER PRIMARY KEY AUTOINCREMENT, market TEXT NOT NULL, symbol TEXT NOT NULL,
 asof TEXT NOT NULL, old_status TEXT, new_status TEXT NOT NULL,
 score INTEGER NOT NULL, details TEXT,
 UNIQUE(market,symbol,asof,new_status)
);
"""

# === Round 3: Scarce-pattern long-term observation pool (7 states) ===
SCARCE_STATES = (
    "SCARCE_ANNUAL",
    "HIGH_QUARTERLY",
    "NORMAL_WATCH",
    "WAIT_WEEKLY_KISS",
    "WAIT_DAILY_KISS",
    "ENTRY_CANDIDATE",
    "STRUCTURE_BROKEN",
)

def _ensure_annual_latch_columns(con: sqlite3.Connection) -> None:
    """Safely migrate legacy stock_tracking tables without deleting old columns or rows."""
    existing = {row[1] for row in con.execute("PRAGMA table_info(stock_tracking)").fetchall()}
    additions = [
        ("tier", "TEXT DEFAULT 'NORMAL'"),
        ("locked_by_annual_pattern", "INTEGER DEFAULT 0"),
        ("annual_pattern_name", "TEXT"),
        ("annual_pattern_date", "TEXT"),
        ("annual_support_level", "REAL"),
        ("priority_bonus", "INTEGER DEFAULT 0"),
        ("watch_stage", "TEXT"),
    ]
    for col, col_def in additions:
        if col not in existing:
            con.execute(f"ALTER TABLE stock_tracking ADD COLUMN {col} {col_def}")
    con.commit()

def connect(path):
    p=Path(path); p.parent.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(p); c.executescript(SCHEMA); _ensure_annual_latch_columns(c); return c

def classify(row,cfg):
    score=int(row.get("score",0))
    if bool(row.get("weekly_buy_pass",False)) and bool(row.get("liquidity_pass",False)):
        return "TECHNICAL_SIGNAL"
    if score>=cfg["observation_pool"]["near_buy_score"]:
        return "NEAR_BUY"
    if score>=cfg["observation_pool"]["watch_score"]:
        return "WATCH"
    return "REJECT"

def update_pool(candidates,path,cfg):
    changes=[]
    if candidates is None or candidates.empty:
        return pd.DataFrame()
    # Validate before creating or changing the pool; never treat Series.asof as a value.
    for _, r in candidates.iterrows():
        if valid_asof(r.get("asof")) is None:
            raise ValueError("观察池候选缺少有效asof日期")
        if str(r["market"]).upper() == "CN" and not valid_cn_code(str(r["symbol"])):
            raise ValueError("观察池A股候选代码非6位，拒绝写入")
    c=connect(path)
    for _,r in candidates.iterrows():
        market=str(r.market).upper(); symbol=str(r.symbol).upper()
        date=valid_asof(r["asof"]); status=classify(r,cfg); score=int(r.get("score",0))
        old=c.execute(
            "SELECT current_status, locked_by_annual_pattern, tier, score "
            "FROM stock_tracking WHERE market=? AND symbol=?",
            (market,symbol),
        ).fetchone()
        old_status=old[0] if old else None
        is_locked=bool(old and int(old[1] or 0)==1)
        if status=="REJECT" and not is_locked and not cfg["observation_pool"].get("track_rejected",False):
            continue
        details=r.to_json(force_ascii=False)
        last_close = (
            float(r.last_close) if pd.notna(r.get("last_close",float("nan"))) else (
                float(r.close) if pd.notna(r.get("close",float("nan"))) else None
            )
        )
        currency = None if pd.isna(r.get("currency")) else str(r.get("currency"))
        if is_locked:
            # Strictly preserve SCARCE_ANNUAL lock fields; never overwrite or auto-expire on regular scans.
            new_score = max(int(old[3] or 0), score)
            c.execute(
                """UPDATE stock_tracking SET
                   last_seen=?, score=?, fundamental_pass=?, liquidity_pass=?,
                   quarterly_pass=MAX(COALESCE(quarterly_pass,0), ?),
                   weekly_setup=?, weekly_buy=?, last_close=COALESCE(?, last_close),
                   currency=COALESCE(?, currency)
                   WHERE market=? AND symbol=?""",
                (
                    date, new_score,
                    int(bool(r.get("fundamental_pass",False))),
                    int(bool(r.get("liquidity_pass",False))),
                    int(bool(r.get("quarterly_proxy_pass",False))),
                    int(bool(r.get("weekly_dual_setup",False))),
                    int(bool(r.get("weekly_buy_pass",False))),
                    last_close, currency, market, symbol,
                ),
            )
            continue

        c.execute("""INSERT INTO stock_tracking
          (market,symbol,first_seen,last_seen,current_status,score,fundamental_pass,
           liquidity_pass,quarterly_pass,weekly_setup,weekly_buy,last_close,currency,reason)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
          ON CONFLICT(market,symbol) DO UPDATE SET
          last_seen=excluded.last_seen,current_status=excluded.current_status,score=excluded.score,
          fundamental_pass=excluded.fundamental_pass,liquidity_pass=excluded.liquidity_pass,
          quarterly_pass=excluded.quarterly_pass,weekly_setup=excluded.weekly_setup,
          weekly_buy=excluded.weekly_buy,last_close=excluded.last_close,currency=excluded.currency,
          reason=excluded.reason""",
          (market,symbol,date,date,status,score,
           int(bool(r.get("fundamental_pass",False))),int(bool(r.get("liquidity_pass",False))),
           int(bool(r.get("quarterly_proxy_pass",False))),int(bool(r.get("weekly_dual_setup",False))),
           int(bool(r.get("weekly_buy_pass",False))),
           last_close, currency,
           str(r.get("failed_checks",""))))
        if old_status!=status:
            c.execute("""INSERT OR IGNORE INTO status_history
              (market,symbol,asof,old_status,new_status,score,details)
              VALUES(?,?,?,?,?,?,?)""",(market,symbol,date,old_status,status,score,details))
            changes.append({"market":market,"symbol":symbol,"date":date,
              "old_status":old_status,"new_status":status,"score":score})
    c.commit(); c.close()
    return pd.DataFrame(changes)

def get_pool(path,status=None):
    c=connect(path)
    q="SELECT * FROM stock_tracking"; args=[]
    if status:
        q+=" WHERE current_status=?"; args.append(status)
    q+=" ORDER BY score DESC,market,symbol"
    x=pd.read_sql_query(q,c,params=args); c.close(); return x

def get_history(path,market=None,symbol=None):
    c=connect(path); q="SELECT * FROM status_history WHERE 1=1"; args=[]
    if market: q+=" AND market=?"; args.append(market.upper())
    if symbol: q+=" AND symbol=?"; args.append(symbol.upper())
    q+=" ORDER BY asof DESC,id DESC"
    x=pd.read_sql_query(q,c,params=args); c.close(); return x

def observation_view(raw_pool, market_db_path=None):
    """Separate current usable records from raw historical evidence."""
    names, blocked = {}, {}
    if market_db_path is not None:
        from daxia.market_data import identity_catalog
        names, blocked = identity_catalog(market_db_path)
    current, quarantined = [], []
    for raw in raw_pool.to_dict("records"):
        market, symbol = str(raw["market"]), str(raw["symbol"])
        key = (market, symbol)
        reason = blocked.get(key)
        if market == "CN" and not valid_cn_code(symbol):
            reason = reason or "A股原始代码非6位，待核验；不补零、不合并"
        seen = valid_asof(raw.get("last_seen"))
        if seen is None:
            reason = (reason + "；" if reason else "") + "旧版最近扫描日期异常，等待重新扫描"
        name, source = names.get(key, ("未登记名称", "未核验"))
        if reason:
            quarantined.append({**raw, "company_name": name, "name_source": source,
                                "quality_reason": reason, "archive_only": True})
        else:
            current.append({**raw, "company_name": name, "name_source": source, "last_seen": seen})
    cols = list(raw_pool.columns) + ["company_name", "name_source"]
    return (pd.DataFrame(current, columns=cols),
            pd.DataFrame(quarantined, columns=cols + ["quality_reason", "archive_only"]))


def export_pool(path,outdir,market_db_path=None):
    out=Path(outdir); out.mkdir(parents=True,exist_ok=True)
    raw_pool=get_pool(path); raw_history=get_history(path)
    pool, quarantined=observation_view(raw_pool, market_db_path)
    blocked = {}
    if market_db_path is not None:
        from daxia.market_data import identity_catalog
        _, blocked = identity_catalog(market_db_path)
    history_keep = [((m, s) not in blocked and (m != "CN" or valid_cn_code(s))
                      and valid_asof(d) is not None)
                    for m,s,d in zip(raw_history["market"],raw_history["symbol"],raw_history["asof"])]
    history=raw_history.loc[history_keep].copy()
    pool.to_csv(out/"observation_pool.csv",index=False,encoding="utf-8-sig")
    history.to_csv(out/"observation_history.csv",index=False,encoding="utf-8-sig")
    quarantined.to_csv(out/"identity_quarantine_ARCHIVE_ONLY.csv",index=False,encoding="utf-8-sig")
    # Preserve all prior rows verbatim; never present this archive as a signal.
    raw_pool.to_csv(out/"observation_pool_RAW_ARCHIVE_ONLY.csv",index=False,encoding="utf-8-sig")
    raw_history.to_csv(out/"observation_history_RAW_ARCHIVE_ONLY.csv",index=False,encoding="utf-8-sig")
    return pool,history


def _storage_date_identity(market, symbol, value):
    """Validate caller-supplied observation keys/dates before opening the DB."""
    if market == "CN" and not valid_cn_code(symbol):
        raise ValueError("观察池A股代码非6位，拒绝写入")
    day = valid_asof(value)
    if day is None:
        raise ValueError("观察池缺少有效日期，拒绝写入")
    return day


def lock_annual_pattern(
    path: str | Path,
    market: str,
    symbol: str,
    pattern_name: str,
    pattern_date: str,
    support_level: float,
    cfg: dict[str, Any],
    is_confirmed: bool = True,
) -> dict[str, Any]:
    """Idempotently latch a CONFIRMED annual scarce pattern into SCARCE_ANNUAL."""
    if not is_confirmed:
        return {"ok": False, "reason": "forming_pattern_not_latched"}
    if support_level is None or float(support_level) <= 0:
        return {"ok": False, "reason": "invalid_support_level"}
    ap = cfg.get("annual_observation_pool", {})
    tier = str(ap.get("default_tier_annual", "SCARCE_ANNUAL"))
    market, symbol = market.upper(), symbol.upper()
    pattern_date = _storage_date_identity(market, symbol, pattern_date)

    con = connect(path)
    try:
        old = con.execute(
            "SELECT current_status, locked_by_annual_pattern, annual_pattern_name, annual_pattern_date, annual_support_level "
            "FROM stock_tracking WHERE market=? AND symbol=?",
            (market, symbol),
        ).fetchone()
        old_status = old[0] if old else None
        already_same = (
            old is not None
            and int(old[1] or 0) == 1
            and old[2] == pattern_name
            and old[3] == pattern_date
            and old[4] is not None
            and abs(float(old[4]) - float(support_level)) < 1e-9
        )
        con.execute(
            """INSERT INTO stock_tracking
               (market, symbol, first_seen, last_seen, current_status, score,
                fundamental_pass, liquidity_pass, quarterly_pass, weekly_setup, weekly_buy,
                last_close, currency, reason, tier, locked_by_annual_pattern,
                annual_pattern_name, annual_pattern_date, annual_support_level, priority_bonus, watch_stage)
               VALUES(?,?,?,?,?,100,0,0,0,0,0,NULL,NULL,?,?,?,?,?,?,100,'WAIT_WEEKLY_KISS')
               ON CONFLICT(market, symbol) DO UPDATE SET
                 last_seen=excluded.last_seen,
                 current_status=?,
                 tier=?,
                 locked_by_annual_pattern=1,
                 annual_pattern_name=excluded.annual_pattern_name,
                 annual_pattern_date=excluded.annual_pattern_date,
                 annual_support_level=excluded.annual_support_level,
                 reason=excluded.reason,
                 score=MAX(stock_tracking.score, 100),
                 priority_bonus=MAX(COALESCE(stock_tracking.priority_bonus,0), 100),
                 watch_stage=COALESCE(NULLIF(stock_tracking.watch_stage,''), 'WAIT_WEEKLY_KISS')""",
            (
                market, symbol, pattern_date, pattern_date, tier,
                f"ANNUAL_LATCH:{pattern_name}", tier, 1,
                pattern_name, pattern_date, float(support_level),
                tier, tier,
            ),
        )
        if not already_same:
            details = json.dumps({
                "event": "ANNUAL_LOCK",
                "pattern": pattern_name,
                "pattern_date": pattern_date,
                "support_level": float(support_level),
                "tier": tier,
            }, ensure_ascii=False)
            con.execute(
                """INSERT OR IGNORE INTO status_history
                   (market, symbol, asof, old_status, new_status, score, details)
                   VALUES(?,?,?,?,?,100,?)""",
                (market, symbol, pattern_date, old_status, tier, details),
            )
        con.commit()
    finally:
        con.close()
    return {
        "ok": True,
        "market": market,
        "symbol": symbol,
        "tier": tier,
        "locked": True,
        "idempotent_noop": already_same,
    }


def register_quarterly_pattern(
    path: str | Path,
    market: str,
    symbol: str,
    pattern_name: str,
    pattern_date: str,
    is_consecutive: bool = False,
    is_confirmed: bool = True,
) -> dict[str, Any]:
    """Register a confirmed quarterly pattern as HIGH_QUARTERLY; NEVER overrides SCARCE_ANNUAL lock."""
    if not is_confirmed:
        return {"ok": False, "reason": "forming_quarterly_pattern_ignored"}
    market, symbol = market.upper(), symbol.upper()
    pattern_date = _storage_date_identity(market, symbol, pattern_date)
    bonus = 50 if is_consecutive else 20
    score = 85 if is_consecutive else 70

    con = connect(path)
    try:
        old = con.execute(
            "SELECT current_status, locked_by_annual_pattern, priority_bonus FROM stock_tracking WHERE market=? AND symbol=?",
            (market, symbol),
        ).fetchone()
        if old and int(old[1] or 0) == 1:
            # Keep SCARCE_ANNUAL locked; stack quarterly bonus strictly upward
            new_bonus = int(old[2] or 0) + bonus if bonus > 0 else int(old[2] or 0)
            # Avoid infinite inflation on duplicate calls by checking status_history
            dup = con.execute(
                "SELECT 1 FROM status_history WHERE market=? AND symbol=? AND asof=? AND new_status='QUARTERLY_PRIORITY_BOOST'",
                (market, symbol, pattern_date),
            ).fetchone()
            if not dup:
                con.execute(
                    "UPDATE stock_tracking SET last_seen=?, quarterly_pass=1, priority_bonus=? WHERE market=? AND symbol=?",
                    (pattern_date, max(int(old[2] or 0), 100 + bonus), market, symbol),
                )
                con.execute(
                    """INSERT OR IGNORE INTO status_history
                       (market, symbol, asof, old_status, new_status, score, details)
                       VALUES(?,?,?,?,?,?,?)""",
                    (
                        market, symbol, pattern_date, old[0], "QUARTERLY_PRIORITY_BOOST",
                        max(100, score),
                        json.dumps({"event": "QUARTERLY_BOOST_ON_ANNUAL_LOCK", "pattern": pattern_name, "consecutive": is_consecutive, "bonus": bonus}, ensure_ascii=False),
                    ),
                )
                con.commit()
            return {
                "ok": True,
                "market": market,
                "symbol": symbol,
                "status": old[0],
                "locked_preserved": True,
                "priority_bonus": max(int(old[2] or 0), 100 + bonus),
                "idempotent_noop": bool(dup),
            }

        old_status = old[0] if old else None
        new_status = "HIGH_QUARTERLY"
        con.execute(
            """INSERT INTO stock_tracking
               (market, symbol, first_seen, last_seen, current_status, score,
                fundamental_pass, liquidity_pass, quarterly_pass, weekly_setup, weekly_buy,
                last_close, currency, reason, tier, locked_by_annual_pattern, priority_bonus, watch_stage)
               VALUES(?,?,?,?,?,?,0,0,1,0,0,NULL,NULL,?,?,0,?,'WAIT_WEEKLY_KISS')
               ON CONFLICT(market, symbol) DO UPDATE SET
                 last_seen=excluded.last_seen,
                 current_status=excluded.current_status,
                 score=MAX(stock_tracking.score, excluded.score),
                 quarterly_pass=1,
                 tier=excluded.tier,
                 priority_bonus=MAX(COALESCE(stock_tracking.priority_bonus,0), excluded.priority_bonus),
                 reason=excluded.reason""",
            (
                market, symbol, pattern_date, pattern_date, new_status, score,
                f"QUARTERLY:{pattern_name}", "HIGH_QUARTERLY", bonus,
            ),
        )
        if old_status != new_status:
            con.execute(
                """INSERT OR IGNORE INTO status_history
                   (market, symbol, asof, old_status, new_status, score, details)
                   VALUES(?,?,?,?,?,?,?)""",
                (market, symbol, pattern_date, old_status, new_status, score,
                 json.dumps({"event": "QUARTERLY_REGISTER", "pattern": pattern_name, "consecutive": is_consecutive}, ensure_ascii=False)),
            )
        con.commit()
    finally:
        con.close()
    return {"ok": True, "market": market, "symbol": symbol, "status": "HIGH_QUARTERLY", "priority_bonus": bonus}


def record_watch_stage(
    path: str | Path,
    market: str,
    symbol: str,
    asof: str,
    stage: str,
    note: str = "",
) -> dict[str, Any]:
    """Update tactical watch stage (WAIT_WEEKLY_KISS / WAIT_DAILY_KISS / ENTRY_CANDIDATE).

    Distinct from SCARCE_ANNUAL lock and distinct from simulated paper fills.
    """
    allowed = {"NORMAL_WATCH", "WAIT_WEEKLY_KISS", "WAIT_DAILY_KISS", "ENTRY_CANDIDATE"}
    st = str(stage).upper()
    if st not in allowed:
        raise ValueError(f"Unsupported watch stage: {stage!r}. Allowed: {sorted(allowed)}")
    market, symbol = market.upper(), symbol.upper()
    asof = _storage_date_identity(market, symbol, asof)
    con = connect(path)
    try:
        row = con.execute(
            "SELECT current_status, watch_stage, score FROM stock_tracking WHERE market=? AND symbol=?",
            (market, symbol),
        ).fetchone()
        if not row:
            return {"ok": False, "reason": "symbol_not_found"}
        old_stage = row[1]
        con.execute(
            "UPDATE stock_tracking SET last_seen=?, watch_stage=? WHERE market=? AND symbol=?",
            (asof, st, market, symbol),
        )
        if old_stage != st:
            con.execute(
                """INSERT OR IGNORE INTO status_history
                   (market, symbol, asof, old_status, new_status, score, details)
                   VALUES(?,?,?,?,?,?,?)""",
                (market, symbol, asof, old_stage or row[0], st, int(row[2] or 0),
                 json.dumps({"event": "WATCH_STAGE_CHANGE", "note": note}, ensure_ascii=False)),
            )
        con.commit()
    finally:
        con.close()
    return {"ok": True, "market": market, "symbol": symbol, "watch_stage": st}


def evaluate_annual_retention(
    path: str | Path,
    market: str,
    symbol: str,
    annual_bars: pd.DataFrame,
    cfg: dict[str, Any],
    asof: str | pd.Timestamp | None = None,
) -> dict[str, Any]:
    """Retain locked annual symbols indefinitely; downgrade ONLY after verifying confirmed annual bars.

    Security guard: raw boolean downgrade flags are strictly forbidden (`TypeError`).
    Break verification is computed internally via `daxia.patterns.is_annual_structure_broken`
    against the DB-stored `annual_support_level` and `annual_pattern_date`.
    """
    if not isinstance(annual_bars, pd.DataFrame):
        raise TypeError(
            "annual_bars must be a pandas DataFrame of annual OHLC bars; "
            "caller-supplied boolean downgrade flags are strictly forbidden."
        )
    from daxia.patterns import is_annual_structure_broken

    market, symbol = market.upper(), symbol.upper()
    asof_str = pd.Timestamp(asof).strftime("%Y-%m-%d") if asof is not None else (
        pd.Timestamp(pd.to_datetime(annual_bars["date"]).max()).strftime("%Y-%m-%d")
        if ("date" in annual_bars.columns and not annual_bars.empty) else ""
    )

    con = connect(path)
    try:
        row = con.execute(
            "SELECT current_status, locked_by_annual_pattern, tier, annual_support_level, annual_pattern_date "
            "FROM stock_tracking WHERE market=? AND symbol=?",
            (market, symbol),
        ).fetchone()
        if not row:
            return {"ok": False, "reason": "symbol_not_found"}
        old_status, locked, tier, support_level, pattern_date = (
            row[0], int(row[1] or 0), row[2], row[3], row[4]
        )
        if not locked:
            return {"ok": True, "action": "noop_not_locked", "current_status": old_status}

        broken, break_reason = is_annual_structure_broken(
            annual_bars=annual_bars,
            support_level=float(support_level) if support_level is not None else 0.0,
            cfg=cfg,
            asof=asof,
            min_bar_date=pattern_date,
        )
        if not broken:
            con.execute(
                "UPDATE stock_tracking SET last_seen=? WHERE market=? AND symbol=?",
                (asof_str or pattern_date, market, symbol),
            )
            con.commit()
            return {
                "ok": True,
                "action": "retained",
                "current_status": old_status,
                "locked": True,
                "detail": break_reason,
            }

        new_status = "STRUCTURE_BROKEN"
        con.execute(
            """UPDATE stock_tracking
               SET last_seen=?, current_status=?, tier='NORMAL',
                   locked_by_annual_pattern=0, watch_stage=NULL, reason=?
               WHERE market=? AND symbol=?""",
            (asof_str, new_status, f"ANNUAL_BREAK:{break_reason}", market, symbol),
        )
        details = json.dumps({
            "event": "ANNUAL_BREAK_DOWNGRADE",
            "reason": break_reason,
            "previous_tier": tier,
            "support_level": float(support_level),
            "pattern_date": pattern_date,
        }, ensure_ascii=False)
        con.execute(
            """INSERT OR IGNORE INTO status_history
               (market, symbol, asof, old_status, new_status, score, details)
               VALUES(?,?,?,?,?,0,?)""",
            (market, symbol, asof_str, old_status, new_status, details),
        )
        con.commit()
    finally:
        con.close()
    return {
        "ok": True,
        "action": "downgraded",
        "old_status": old_status,
        "new_status": new_status,
        "detail": break_reason,
    }
