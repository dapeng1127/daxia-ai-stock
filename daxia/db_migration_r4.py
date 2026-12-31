"""Offline, audit-only migration of an immutable legacy three-database snapshot.

Run: python -m daxia.db_migration_r4 --source OLD_ARCHIVE_DIR --output NEW_DIR
Never pass an active application data directory. The destination must not exist.
No network, scanner, alert dispatch or strategy evaluation is performed.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack, closing
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from typing import Any

from daxia import alerts, market_data, observer
from daxia.symbol_identity import legacy_identity_gate, valid_asof

_FILES = ("market_data.sqlite3", "observation_pool.sqlite3", "alerts.sqlite3")
_TABLES = {
    _FILES[0]: {"symbol_master": ("market", "symbol"),
                "daily_bars": ("market", "symbol", "date"),
                "import_log": ("id",)},
    _FILES[1]: {"stock_tracking": ("id",), "status_history": ("id",)},
    _FILES[2]: {"signal_events": ("id",), "notification_log": ("id",)},
}
_MASTER_COLS = ("market", "symbol", "company_name", "exchange", "currency", "active")
_BAR_COLS = ("market", "symbol", "date", "open", "high", "low", "close", "volume",
             "turnover", "currency", "adjustment", "source")


def sha256_file(path: Path) -> str:
    with path.open("rb") as f:
        digest = hashlib.sha256()
        for block in iter(lambda: f.read(1048576), b""):
            digest.update(block)
        return digest.hexdigest()


def _json(value: Any) -> str:
    # Reject unsupported source values instead of inventing a text replacement.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False)


def _source_open(path: Path) -> sqlite3.Connection:
    # Immutable must not be used on a changing DB or one with unapplied WAL.
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"Expected a regular snapshot file: {path.name}")
    if any(path.with_name(path.name + suffix).exists() for suffix in
           ("-wal", "-shm", "-journal")):
        raise ValueError(f"SQLite sidecar exists: {path.name}; close/export snapshot first")
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    try:
        if [tuple(row) for row in con.execute("PRAGMA quick_check")] != [("ok",)]:
            raise ValueError(f"SQLite integrity failed: {path.name}")
    except Exception:
        con.close()
        raise
    return con


def _checked_tables(con: sqlite3.Connection, db: str) -> None:
    actual = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
              if r[0] != "sqlite_sequence"}
    if actual != set(_TABLES[db]):
        raise ValueError(f"Unexpected legacy tables in {db}: {sorted(actual)}")
    for table, key in _TABLES[db].items():
        cols = {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}
        if not set(key).issubset(cols):
            raise ValueError(f"Missing identity key {db}/{table}")


def _has_name(value) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.strip().lower() not in {
        "nan", "none", "<na>", "null"
    }


def _bar_quality(row) -> str | None:
    if not isinstance(row["date"], str) or valid_asof(row["date"]) != row["date"]:
        return "INVALID_DAILY_DATE"
    values = [row[name] for name in ("open", "high", "low", "close", "volume")]
    if any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in values):
        return "MISSING_OR_INVALID_OHLCV"
    op, hi, lo, cl, vol = values
    if min(op, hi, lo, cl) <= 0 or vol < 0 or hi < max(op, lo, cl) or lo > min(op, hi, cl):
        return "INCONSISTENT_OHLCV"
    return None


def _derived_reason(table: str, row: dict) -> str:
    date_fields = {
        "stock_tracking": ("first_seen", "last_seen"),
        "status_history": ("asof",),
        "signal_events": ("signal_date",),
    }.get(table, ())
    invalid = [f for f in date_fields
               if not isinstance(row[f], str) or valid_asof(row[f]) != row[f]]
    if invalid:
        return "INVALID_LEGACY_DATE:" + ",".join(invalid)
    return "LEGACY_DERIVED_STATE_REQUIRES_RESCAN" if table != "import_log" else "LEGACY_IMPORT_HISTORY"


def migrate_snapshot(source_dir: str | Path, output_dir: str | Path) -> dict:
    src, dest = Path(source_dir).resolve(), Path(output_dir).resolve()
    if src == dest or src in dest.parents or dest in src.parents:
        raise ValueError("Use a separate output directory, neither source nor a child/parent")
    if dest.exists():
        raise FileExistsError("Refusing overwrite; output directory must not exist")
    paths = {name: src / name for name in _FILES}
    with ExitStack() as stack:
        # Validate the source before creating any output.
        old = {name: stack.enter_context(closing(_source_open(path)))
               for name, path in paths.items()}
        starts = {name: sha256_file(path) for name, path in paths.items()}
        for name in paths:
            _checked_tables(old[name], name)
        dest.mkdir(exist_ok=False)
        marker = dest / "INCOMPLETE_DO_NOT_USE.txt"
        marker.write_text("Migration incomplete; do not use or promote.\n", encoding="utf-8")
        (dest / "AUDIT_ONLY.txt").write_text(
            "OFFLINE AUDIT STAGING ONLY. No exchange identity was independently verified. "
            "Retained names, active flags and bars are historical inputs, not approved "
            "securities, market coverage certification or trade signals. Do not install "
            "over an existing database. Data AI must approve identity and provenance first.\n",
            encoding="utf-8",
        )
        new = stack.enter_context(closing(market_data.connect(dest / _FILES[0])))
        pool = stack.enter_context(closing(observer.connect(dest / _FILES[1])))
        alert = stack.enter_context(closing(alerts.connect_alerts(dest / _FILES[2])))
        ledger = stack.enter_context(closing(sqlite3.connect(dest / "migration_ledger.sqlite3")))
        ledger.execute("""CREATE TABLE row_disposition (
             source_db TEXT NOT NULL, source_table TEXT NOT NULL, source_key_json TEXT NOT NULL,
             source_row_sha256 TEXT NOT NULL, disposition TEXT NOT NULL, reason TEXT NOT NULL,
             PRIMARY KEY(source_db,source_table,source_key_json))""")
        ledger.execute("""CREATE TABLE source_manifest (
             source_db TEXT PRIMARY KEY, sha256 TEXT NOT NULL, bytes INTEGER NOT NULL)""")
        ledger.executemany("INSERT INTO source_manifest VALUES(?,?,?)",
                           [(k, starts[k], paths[k].stat().st_size) for k in paths])

        counts: Counter = Counter()
        reason_counts: Counter = Counter()

        def log(db: str, table: str, row: dict, status: str, reason: str):
            key = _json([row[k] for k in _TABLES[db][table]])
            row_hash = hashlib.sha256(_json(row).encode("utf-8")).hexdigest()
            ledger.execute("INSERT INTO row_disposition VALUES(?,?,?,?,?,?)",
                           (db, table, key, row_hash, status, reason))
            counts[(db, table, status)] += 1
            reason_counts[(db, table, reason)] += 1

        # Reuse production detection of short/exact overlap conflicts. Names
        # cannot be guessed, so retain only structural and conflict-eligible
        # rows with an existing nonplaceholder name, as pending evidence.
        market = old[_FILES[0]]
        blocked_raw, aliases = legacy_identity_gate(market)
        blocked = {key: "LEGACY_SHORT_OR_OVERLAP_CONFLICT: " + reason
                   for key, reason in blocked_raw.items()}
        masters = set()
        for raw in market.execute("SELECT * FROM symbol_master ORDER BY market,symbol"):
            row = dict(raw)
            key = row["market"], row["symbol"]
            masters.add(key)
            if not _has_name(row["company_name"]):
                blocked[key] = blocked.get(key, "") + "; MISSING_HISTORICAL_NAME"
            if key[0] not in {"CN", "US", "HK"} or not isinstance(key[1], str) or not key[1].strip():
                blocked[key] = blocked.get(key, "") + "; MALFORMED_SECURITY_KEY"

        # A source bar with no master cannot establish identity by itself.
        for raw in market.execute("SELECT DISTINCT market,symbol FROM daily_bars"):
            key = tuple(raw)
            if key not in masters:
                blocked[key] = blocked.get(key, "") + "; NO_HISTORICAL_SYMBOL_MASTER"
        new.execute("""CREATE TABLE r4_migration_identity_quarantine (
            market TEXT NOT NULL, symbol TEXT NOT NULL, reason TEXT NOT NULL,
            PRIMARY KEY(market,symbol))""")
        new.executemany("INSERT INTO r4_migration_identity_quarantine VALUES(?,?,?)",
                        [(m, s, reason.lstrip("; ")) for (m, s), reason in sorted(blocked.items())])
        new.execute("""CREATE TABLE r4_migration_metadata (
            key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
        new.executemany("INSERT INTO r4_migration_metadata VALUES(?,?)", [
            ("scope", "AUDIT_ONLY"),
            ("external_identity_status", "PENDING_DATA_AI_VALIDATION"),
            ("source_market_sha256", starts[_FILES[0]]),
        ])
        pending = "STAGED_EXTERNAL_IDENTITY_PENDING"
        quarantined = "QUARANTINED_ARCHIVE_ONLY"
        for raw in market.execute("SELECT * FROM symbol_master ORDER BY market,symbol"):
            row = dict(raw)
            key = row["market"], row["symbol"]
            if key in blocked:
                log(_FILES[0], "symbol_master", row, quarantined, blocked[key].lstrip("; "))
                continue
            cols = _MASTER_COLS + ("name_source",)
            new.execute("INSERT INTO symbol_master(" + ",".join(cols) +
                        ") VALUES(" + ",".join("?" for _ in cols) + ")",
                        tuple(row.get(col) for col in cols))
            log(_FILES[0], "symbol_master", row, pending, "HISTORICAL_NAME_NOT_EXTERNALLY_VERIFIED")
        for raw in market.execute("SELECT * FROM daily_bars ORDER BY market,symbol,date"):
            row = dict(raw)
            key = row["market"], row["symbol"]
            reason = blocked.get(key) or _bar_quality(row)
            if reason:
                log(_FILES[0], "daily_bars", row, quarantined, reason.lstrip("; "))
                continue
            new.execute("INSERT INTO daily_bars(" + ",".join(_BAR_COLS) +
                        ") VALUES(" + ",".join("?" for _ in _BAR_COLS) + ")",
                        tuple(row[col] for col in _BAR_COLS))
            log(_FILES[0], "daily_bars", row, pending, "STRUCTURAL_OHLCV_ONLY_NOT_EXTERNALLY_VERIFIED")

        # Never carry an old strategy-derived observation, alert or notification
        # into the fresh tables, even if its date happens to have valid syntax.
        for db, tables in _TABLES.items():
            for table, keys in tables.items():
                if table in {"symbol_master", "daily_bars"}:
                    continue
                for raw in old[db].execute(f'SELECT * FROM "{table}" ORDER BY ' + ",".join(keys)):
                    row = dict(raw)
                    log(db, table, row, "LEGACY_ARCHIVE_ONLY", _derived_reason(table, row))
        new.commit()
        pool.commit()
        alert.commit()
        ledger.commit()
        source_counts = {}
        disposition = []
        for db, tables in _TABLES.items():
            for table in tables:
                count = old[db].execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                recorded = sum(v for (d, t, status), v in counts.items() if d == db and t == table)
                if count != recorded:
                    raise RuntimeError(f"Disposition mismatch {db}/{table}: {count} != {recorded}")
                source_counts[f"{db}/{table}"] = count
        for (db, table, status), count in sorted(counts.items()):
            disposition.append(dict(source_db=db, table=table, disposition=status, count=count))
        for name, path in paths.items():
            if starts[name] != sha256_file(path):
                raise RuntimeError("Source snapshot changed; do not use incomplete migration")
        for con in (new, pool, alert, ledger):
            if [tuple(row) for row in con.execute("PRAGMA quick_check")] != [("ok",)]:
                raise RuntimeError("Destination SQLite quick_check failed")
        operational_blocked, _ = legacy_identity_gate(new)
        op_master = sum((m, s) not in operational_blocked for m, s in
                        new.execute("SELECT market,symbol FROM symbol_master"))
        op_bars = sum((m, s) not in operational_blocked for m, s in
                      new.execute("SELECT market,symbol FROM daily_bars"))
        if op_master or op_bars:
            raise RuntimeError("Audit-only safety gate failed closed; candidate remains incomplete")
        summary = {
            "scope": "AUDIT_ONLY_EXTERNAL_IDENTITIES_PENDING",
            "operational_gate_eligible_masters": op_master,
            "operational_gate_eligible_bars": op_bars,
            "source_sha256": starts, "source_counts": source_counts,
            "source_identity_conflict_keys": len(blocked_raw),
            "possible_short_code_matches": len(aliases),
            "persistent_quarantined_identity_keys": len(blocked),
            "disposition": disposition,
            "reason_counts": [dict(source_db=db, table=table, reason=reason, count=count)
                              for (db, table, reason), count in sorted(reason_counts.items())],
            "candidate_master_by_market": [list(r) for r in new.execute(
                "SELECT market,COUNT(*) FROM symbol_master GROUP BY market ORDER BY market")],
            "candidate_bars_by_market": [list(r) for r in new.execute(
                "SELECT market,COUNT(*),COUNT(DISTINCT symbol),MIN(date),MAX(date) "
                "FROM daily_bars GROUP BY market ORDER BY market")],
            "candidate_observations": pool.execute("SELECT COUNT(*) FROM stock_tracking").fetchone()[0],
            "candidate_alerts": alert.execute("SELECT COUNT(*) FROM signal_events").fetchone()[0],
            "candidate_notifications": alert.execute("SELECT COUNT(*) FROM notification_log").fetchone()[0],
            "source_hashes_unchanged": True,
        }
    summary["candidate_db_sha256"] = {
        name: sha256_file(dest / name) for name in (*_FILES, "migration_ledger.sqlite3")
    }
    (dest / "migration_report.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                               encoding="utf-8")
    marker.unlink()
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    summary = migrate_snapshot(args.source, args.output)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
