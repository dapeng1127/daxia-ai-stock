"""Read-only symbol identity gate. Never guess what a legacy short CN code meant."""
from __future__ import annotations
import re
from datetime import date, datetime
import pandas as pd

CN_CODE = re.compile(r"[0-9]{6}\Z")
SHORT_CODE = re.compile(r"[0-9]{1,5}\Z")
BAR_FIELDS = ("open", "high", "low", "close", "volume")


def valid_cn_code(value):
    return isinstance(value, str) and CN_CODE.fullmatch(value) is not None


def valid_asof(value):
    """Daily scanning stores a date, not a wall-clock time; do not invent one."""
    if value is None or callable(value):
        return None
    try:
        if pd.isna(value):
            return None
        if isinstance(value, (date, datetime, pd.Timestamp)):
            return pd.Timestamp(value).date().isoformat()
        if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            return date.fromisoformat(value).isoformat()
    except (ValueError, TypeError, OverflowError):
        pass
    return None


AUDIT_ONLY_MESSAGE = "R4迁移审计候选，外部证券身份核验未完成；禁止普通扫描及更新"


def is_audit_only(conn):
    """Only migration staging databases carry this marker; normal DBs unchanged."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND "
                        "name='r4_migration_metadata'").fetchone():
        return False
    metadata = dict(conn.execute("SELECT key,value FROM r4_migration_metadata"))
    return (metadata.get("scope") == "AUDIT_ONLY" or
            metadata.get("external_identity_status") == "PENDING_DATA_AI_VALIDATION")


def legacy_identity_gate(conn):
    """Return (blocked reason by exact key, possible aliases), without modifying rows."""
    bad = conn.execute(
        """SELECT symbol FROM symbol_master WHERE market='CN' AND
              (length(symbol)<>6 OR symbol GLOB '*[^0-9]*')
           UNION SELECT DISTINCT symbol FROM daily_bars WHERE market='CN' AND
              (length(symbol)<>6 OR symbol GLOB '*[^0-9]*')"""
    ).fetchall()
    blocked = {("CN", symbol): "A股代码非6位，原档保留，禁止推测补零" for (symbol,) in bad}
    aliases = {}
    for (symbol,) in bad:
        if SHORT_CODE.fullmatch(symbol):
            aliases.setdefault(symbol.zfill(6), []).append(symbol)
    # Compare overlapping *raw* observations only. A potential zero-padding match
    # is a collision to review, not proof of identity or a merge instruction.
    for canonical, shorts in aliases.items():
        for short in shorts:
            mismatch = conn.execute(
                """SELECT 1 FROM daily_bars short JOIN daily_bars exact
                   ON exact.market='CN' AND exact.symbol=? AND exact.date=short.date
                   WHERE short.market='CN' AND short.symbol=? AND
                   (short.open IS NOT exact.open OR short.high IS NOT exact.high OR
                    short.low IS NOT exact.low OR short.close IS NOT exact.close OR
                    short.volume IS NOT exact.volume) LIMIT 1""",
                (canonical, short),
            ).fetchone()
            if mismatch:
                reason = f"可能短码 {short} 与 {canonical} 同日OHLC/量冲突；两组原档保留，待核验"
                blocked[("CN", short)] = reason
                blocked[("CN", canonical)] = reason
    # A migrated audit candidate may have moved inconsistent rows out of the
    # operational tables. Keep their unresolved identity gate persistent; a
    # subsequent directory update is not proof that historic conflicts resolved.
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND "
                    "name='r4_migration_identity_quarantine'").fetchone():
        for market, symbol, reason in conn.execute(
                "SELECT market,symbol,reason FROM r4_migration_identity_quarantine"):
            blocked[(market, symbol)] = reason
    # The audit migration is deliberately not an operational securities list.
    # No automated approval or unlocking path exists. A regular DB has no
    # migration metadata table and retains prior semantics.
    if is_audit_only(conn):
        for market, symbol in conn.execute(
                "SELECT market,symbol FROM symbol_master "
                "UNION SELECT DISTINCT market,symbol FROM daily_bars"):
            blocked.setdefault((market, symbol), AUDIT_ONLY_MESSAGE)
    return blocked, aliases


def incoming_alias_conflict(conn, row, aliases):
    """Reject incoming exact-code bars that collide with unverified historic short bars."""
    for short in aliases.get(row["symbol"], []):
        old = conn.execute(
            """SELECT open,high,low,close,volume FROM daily_bars
               WHERE market='CN' AND symbol=? AND date=?""",
            (short, row["date"]),
        ).fetchone()
        if old is not None and tuple(old) != tuple(row[k] for k in BAR_FIELDS):
            return f"与旧短码 {short} 同日OHLC/量冲突；拒绝写入，原档不变"
    return None
