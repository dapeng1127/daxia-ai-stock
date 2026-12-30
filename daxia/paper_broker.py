"""Isolated CN/US offline SQLite paper trading ledger (Round 3 hardened).

Strictly simulated (Paper Trading ONLY). Never connects to any real broker.
All executed fills are explicitly tagged `price_type="SIMULATED"`.

Key Round-3 fixes:
  1. Upgraded from single `opened_date` to FIFO lot tracking (`position_lots`),
     so same-day additional buys NEVER inherit an older lot's sellability.
  2. Dynamic A-share T+1 sellability via `daxia.trading_calendar.next_trading_day`
     (handles weekends and configured/official holidays, not just naive +1 day).
  3. Strict integer & 100-share lot validation for A-share buys (rejects floats
     like 100.5, NaN/Inf, and non-multiples of 100).
  4. Compliant A-share odd-lot full liquidation support (e.g. 50/50 or 150/150
     or 100+50), while rejecting partial odd-lot sells (e.g. 30/50 or 120/150).
  5. Idempotent `client_order_id` prevents duplicate deductions or double fills.
  6. Explicit `BEGIN IMMEDIATE` / `COMMIT` / `ROLLBACK` transaction protection.
  7. Strict CN (CNY) vs US (USD) account isolation + automatic migration of legacy
     R2 `positions` rows into `position_lots`.
"""
from __future__ import annotations

from datetime import date
import math
import sqlite3
from pathlib import Path
from typing import Any
import pandas as pd

from daxia.trading_calendar import next_trading_day

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    market TEXT PRIMARY KEY,
    currency TEXT NOT NULL,
    initial_cash REAL NOT NULL,
    cash REAL NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS positions (
    market TEXT NOT NULL,
    symbol TEXT NOT NULL,
    qty REAL NOT NULL,
    avg_cost REAL NOT NULL,
    opened_date TEXT NOT NULL,
    PRIMARY KEY (market, symbol)
);
CREATE TABLE IF NOT EXISTS position_lots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    market TEXT NOT NULL,
    symbol TEXT NOT NULL,
    acquired_date TEXT NOT NULL,
    qty REAL NOT NULL,
    cost_per_share REAL NOT NULL,
    client_order_id TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_order_id TEXT UNIQUE NOT NULL,
    trade_date TEXT NOT NULL,
    market TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    qty REAL NOT NULL,
    price REAL NOT NULL,
    price_type TEXT NOT NULL DEFAULT 'SIMULATED',
    commission REAL NOT NULL,
    stamp_duty REAL NOT NULL DEFAULT 0.0,
    reason TEXT,
    realized_pnl REAL
);
CREATE TABLE IF NOT EXISTS equity_curve (
    market TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    cash REAL NOT NULL,
    market_value REAL NOT NULL,
    total_equity REAL NOT NULL,
    unrealized_pnl REAL NOT NULL,
    PRIMARY KEY (market, trade_date)
);
"""


def _is_valid_pos_num(v: Any) -> bool:
    try:
        fv = float(v)
        return math.isfinite(fv) and fv > 0.0
    except Exception:
        return False


def _is_exact_int(v: Any) -> bool:
    try:
        fv = float(v)
        return math.isfinite(fv) and abs(fv - round(fv)) <= 1e-9
    except Exception:
        return False


class PaperBroker:
    def __init__(
        self,
        db_path: str | Path,
        cfg: dict[str, Any] | None = None,
        cn_holidays: set[str | date] | None = None,
    ):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.full_cfg = cfg or {}
        pt = self.full_cfg.get("paper_trading", {}) or {}
        self.cn_holidays = cn_holidays
        self.cfg = {
            "initial_cash_cny": float(pt.get("initial_cash_cny", 100000.0)),
            "initial_cash_usd": float(pt.get("initial_cash_usd", 100000.0)),
            "commission_rate_cn": float(pt.get("commission_rate_cn", 0.0005)),
            "stamp_duty_sell_cn": float(pt.get("stamp_duty_sell_cn", 0.001)),
            "commission_rate_us": float(pt.get("commission_rate_us", 0.0005)),
            "cn_t_plus_1": bool(pt.get("cn_t_plus_1", True)),
            "cn_lot_size": int(pt.get("cn_lot_size", 100)),
            "us_lot_size": int(pt.get("us_lot_size", 1)),
            "allow_cn_odd_lot_full_liquidation": bool(pt.get("allow_cn_odd_lot_full_liquidation", True)),
        }
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path)
        con.isolation_level = None  # explicit transaction control
        return con

    def _safe_rollback(self, con: sqlite3.Connection) -> None:
        try:
            if con.in_transaction:
                con.execute("ROLLBACK")
        except Exception:
            pass

    def _init_db(self) -> None:
        con = self._connect()
        try:
            con.executescript(SCHEMA)
            con.execute("BEGIN IMMEDIATE")
            for market, currency, init_cash in (
                ("CN", "CNY", self.cfg["initial_cash_cny"]),
                ("US", "USD", self.cfg["initial_cash_usd"]),
            ):
                row = con.execute("SELECT market FROM accounts WHERE market=?", (market,)).fetchone()
                if row is None:
                    con.execute(
                        "INSERT INTO accounts(market, currency, initial_cash, cash, updated_at) VALUES(?,?,?,?, 'init')",
                        (market, currency, init_cash, init_cash),
                    )
            # Migrate legacy R2 aggregate positions lacking position_lots entries
            legacy_rows = con.execute(
                "SELECT market, symbol, qty, avg_cost, opened_date FROM positions WHERE qty > 0"
            ).fetchall()
            for market, symbol, qty, avg_cost, opened_date in legacy_rows:
                has_lots = con.execute(
                    "SELECT COUNT(*) FROM position_lots WHERE market=? AND symbol=?",
                    (market, symbol),
                ).fetchone()[0]
                if has_lots == 0:
                    con.execute(
                        """INSERT OR IGNORE INTO position_lots(
                            market, symbol, acquired_date, qty, cost_per_share, client_order_id
                        ) VALUES(?,?,?,?,?,?)""",
                        (market, symbol, opened_date, float(qty), float(avg_cost), f"MIGRATED:{market}:{symbol}"),
                    )
            con.execute("COMMIT")
        except Exception:
            self._safe_rollback(con)
            raise
        finally:
            con.close()

    def _sync_aggregate_position(self, con: sqlite3.Connection, market: str, symbol: str) -> None:
        rows = con.execute(
            "SELECT qty, cost_per_share, acquired_date FROM position_lots "
            "WHERE market=? AND symbol=? AND qty > 1e-9 ORDER BY acquired_date ASC, id ASC",
            (market, symbol),
        ).fetchall()
        if not rows:
            con.execute("DELETE FROM positions WHERE market=? AND symbol=?", (market, symbol))
            return
        total_qty = sum(float(r[0]) for r in rows)
        total_cost = sum(float(r[0]) * float(r[1]) for r in rows)
        avg_cost = total_cost / total_qty
        earliest_date = str(rows[0][2])
        con.execute(
            """INSERT INTO positions(market, symbol, qty, avg_cost, opened_date)
               VALUES(?,?,?,?,?)
               ON CONFLICT(market, symbol) DO UPDATE SET
                 qty=excluded.qty, avg_cost=excluded.avg_cost, opened_date=excluded.opened_date""",
            (market, symbol, total_qty, avg_cost, earliest_date),
        )

    def _lot_is_sellable(self, market: str, acquired_date: str, trade_date: str) -> bool:
        if market != "CN" or not self.cfg["cn_t_plus_1"]:
            return True
        sellable_from = next_trading_day(
            "CN",
            acquired_date,
            holidays=self.cn_holidays,
            cfg=self.full_cfg,
        ).isoformat()
        return str(trade_date)[:10] >= sellable_from

    def get_cash(self, market: str) -> float:
        m = str(market).upper()
        con = self._connect()
        try:
            row = con.execute("SELECT cash FROM accounts WHERE market=?", (m,)).fetchone()
            if row is None:
                raise ValueError(f"Unknown paper account market: {market}")
            return float(row[0])
        finally:
            con.close()

    def get_lots(self, market: str | None = None, symbol: str | None = None) -> list[dict[str, Any]]:
        con = self._connect()
        try:
            q = "SELECT id, market, symbol, acquired_date, qty, cost_per_share, client_order_id FROM position_lots WHERE qty > 1e-9"
            args: list[Any] = []
            if market:
                q += " AND market=?"
                args.append(str(market).upper())
            if symbol:
                q += " AND symbol=?"
                args.append(str(symbol).upper())
            q += " ORDER BY market, symbol, acquired_date ASC, id ASC"
            rows = con.execute(q, args).fetchall()
        finally:
            con.close()
        return [
            {
                "id": int(r[0]),
                "market": str(r[1]),
                "symbol": str(r[2]),
                "acquired_date": str(r[3]),
                "qty": float(r[4]),
                "cost_per_share": float(r[5]),
                "client_order_id": str(r[6]),
            }
            for r in rows
        ]

    def get_sellable_qty(self, market: str, symbol: str, trade_date: str) -> float:
        m, s = str(market).upper(), str(symbol).upper()
        lots = self.get_lots(m, s)
        return float(sum(l["qty"] for l in lots if self._lot_is_sellable(m, l["acquired_date"], trade_date)))

    def get_positions(self, market: str | None = None) -> dict[tuple[str, str], dict[str, Any]]:
        con = self._connect()
        try:
            if market:
                rows = con.execute(
                    "SELECT market, symbol, qty, avg_cost, opened_date FROM positions WHERE market=? AND qty > 1e-9",
                    (str(market).upper(),),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT market, symbol, qty, avg_cost, opened_date FROM positions WHERE qty > 1e-9"
                ).fetchall()
        finally:
            con.close()
        return {
            (str(m).upper(), str(s).upper()): {
                "qty": float(q),
                "avg_cost": float(c),
                "opened_date": str(d),
            }
            for m, s, q, c, d in rows
        }

    def execute_buy(
        self,
        client_order_id: str,
        trade_date: str,
        market: str,
        symbol: str,
        qty: float,
        price: float,
        reason: str = "",
    ) -> dict[str, Any]:
        cid = str(client_order_id or "").strip()
        if not cid:
            return {"ok": False, "error": "empty_client_order_id"}
        m, s = str(market).upper(), str(symbol).upper()
        if m not in {"CN", "US"}:
            return {"ok": False, "error": f"unsupported_market:{m}"}
        if not _is_valid_pos_num(price) or not _is_valid_pos_num(qty):
            return {"ok": False, "error": "invalid_price_or_qty"}

        qty_f = float(qty)
        price_f = float(price)
        if m == "CN":
            if not _is_exact_int(qty_f):
                return {"ok": False, "error": "cn_non_integer_qty"}
            lot = self.cfg["cn_lot_size"]
            if int(round(qty_f)) % lot != 0:
                return {"ok": False, "error": f"cn_lot_size_violation:must_be_multiple_of_{lot}"}
            qty_f = float(int(round(qty_f)))

        comm_rate = self.cfg["commission_rate_cn"] if m == "CN" else self.cfg["commission_rate_us"]
        gross = qty_f * price_f
        comm = round(gross * comm_rate, 4)
        total_cost = round(gross + comm, 4)

        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            dup = con.execute("SELECT id FROM orders WHERE client_order_id=?", (cid,)).fetchone()
            if dup is not None:
                self._safe_rollback(con)
                return {"ok": False, "error": "duplicate_order", "client_order_id": cid}

            cash_row = con.execute("SELECT cash FROM accounts WHERE market=?", (m,)).fetchone()
            cash = float(cash_row[0]) if cash_row else 0.0
            if cash < total_cost:
                self._safe_rollback(con)
                return {"ok": False, "error": "insufficient_cash", "cash": cash, "required": total_cost}

            con.execute(
                """INSERT INTO position_lots(
                    market, symbol, acquired_date, qty, cost_per_share, client_order_id
                ) VALUES(?,?,?,?,?,?)""",
                (m, s, str(trade_date)[:10], qty_f, total_cost / qty_f, cid),
            )
            self._sync_aggregate_position(con, m, s)
            con.execute(
                "UPDATE accounts SET cash=ROUND(cash-?, 4), updated_at=? WHERE market=?",
                (total_cost, str(trade_date)[:10], m),
            )
            con.execute(
                """INSERT INTO orders(
                    client_order_id, trade_date, market, symbol, side, qty, price,
                    price_type, commission, stamp_duty, reason, realized_pnl
                ) VALUES(?,?,?,?,?,?,?,'SIMULATED',?,0.0,?,NULL)""",
                (cid, str(trade_date)[:10], m, s, "BUY", qty_f, price_f, comm, reason),
            )
            con.execute("COMMIT")
            return {
                "ok": True,
                "client_order_id": cid,
                "market": m,
                "symbol": s,
                "side": "BUY",
                "qty": qty_f,
                "price": price_f,
                "price_type": "SIMULATED",
                "commission": comm,
                "total_cost": total_cost,
            }
        except Exception:
            self._safe_rollback(con)
            raise
        finally:
            con.close()

    def execute_sell(
        self,
        client_order_id: str,
        trade_date: str,
        market: str,
        symbol: str,
        qty: float,
        price: float,
        reason: str = "",
    ) -> dict[str, Any]:
        cid = str(client_order_id or "").strip()
        if not cid:
            return {"ok": False, "error": "empty_client_order_id"}
        m, s = str(market).upper(), str(symbol).upper()
        if m not in {"CN", "US"}:
            return {"ok": False, "error": f"unsupported_market:{m}"}
        if not _is_valid_pos_num(price) or not _is_valid_pos_num(qty):
            return {"ok": False, "error": "invalid_price_or_qty"}

        qty_f = float(qty)
        price_f = float(price)
        td_str = str(trade_date)[:10]
        if m == "CN":
            if not _is_exact_int(qty_f):
                return {"ok": False, "error": "cn_non_integer_qty"}
            qty_f = float(int(round(qty_f)))

        comm_rate = self.cfg["commission_rate_cn"] if m == "CN" else self.cfg["commission_rate_us"]
        duty_rate = self.cfg["stamp_duty_sell_cn"] if m == "CN" else 0.0
        gross = qty_f * price_f
        comm = round(gross * comm_rate, 4)
        duty = round(gross * duty_rate, 4)
        proceeds = round(gross - comm - duty, 4)

        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            dup = con.execute("SELECT id FROM orders WHERE client_order_id=?", (cid,)).fetchone()
            if dup is not None:
                self._safe_rollback(con)
                return {"ok": False, "error": "duplicate_order", "client_order_id": cid}

            all_lots = con.execute(
                "SELECT id, acquired_date, qty, cost_per_share FROM position_lots "
                "WHERE market=? AND symbol=? AND qty > 1e-9 ORDER BY acquired_date ASC, id ASC",
                (m, s),
            ).fetchall()
            total_qty = sum(float(r[2]) for r in all_lots)
            if total_qty + 1e-9 < qty_f:
                self._safe_rollback(con)
                return {"ok": False, "error": "insufficient_position", "total_qty": total_qty, "requested_qty": qty_f}

            sellable_lots = [r for r in all_lots if self._lot_is_sellable(m, str(r[1]), td_str)]
            sellable_qty = sum(float(r[2]) for r in sellable_lots)
            if sellable_qty + 1e-9 < qty_f:
                self._safe_rollback(con)
                return {
                    "ok": False,
                    "error": "cn_t_plus_1_violation",
                    "total_qty": total_qty,
                    "sellable_qty": sellable_qty,
                    "frozen_qty": round(total_qty - sellable_qty, 4),
                    "requested_qty": qty_f,
                }

            # A-share odd-lot sell rule: non-100 multiples allowed ONLY for full clearance of sellable shares
            if m == "CN":
                lot_size = self.cfg["cn_lot_size"]
                req_i = int(round(qty_f))
                sellable_i = int(round(sellable_qty))
                if req_i % lot_size != 0:
                    if not (self.cfg["allow_cn_odd_lot_full_liquidation"] and req_i == sellable_i):
                        self._safe_rollback(con)
                        return {
                            "ok": False,
                            "error": "cn_odd_lot_violation",
                            "requested_qty": qty_f,
                            "sellable_qty": sellable_qty,
                        }

            # FIFO consumption across sellable lots
            remaining = qty_f
            cost_consumed = 0.0
            for lot_id, _acq, lot_qty, lot_cost in sellable_lots:
                if remaining <= 1e-9:
                    break
                take = min(remaining, float(lot_qty))
                cost_consumed += take * float(lot_cost)
                new_lot_qty = float(lot_qty) - take
                if new_lot_qty <= 1e-9:
                    con.execute("DELETE FROM position_lots WHERE id=?", (lot_id,))
                else:
                    con.execute("UPDATE position_lots SET qty=? WHERE id=?", (new_lot_qty, lot_id))
                remaining -= take

            realized = round(proceeds - cost_consumed, 4)
            self._sync_aggregate_position(con, m, s)
            con.execute(
                "UPDATE accounts SET cash=ROUND(cash+?, 4), updated_at=? WHERE market=?",
                (proceeds, td_str, m),
            )
            con.execute(
                """INSERT INTO orders(
                    client_order_id, trade_date, market, symbol, side, qty, price,
                    price_type, commission, stamp_duty, reason, realized_pnl
                ) VALUES(?,?,?,?,?,?,?,'SIMULATED',?,?,?,?)""",
                (cid, td_str, m, s, "SELL", qty_f, price_f, comm, duty, reason, realized),
            )
            con.execute("COMMIT")
            return {
                "ok": True,
                "client_order_id": cid,
                "market": m,
                "symbol": s,
                "side": "SELL",
                "qty": qty_f,
                "price": price_f,
                "price_type": "SIMULATED",
                "commission": comm,
                "stamp_duty": duty,
                "realized_pnl": realized,
            }
        except Exception:
            self._safe_rollback(con)
            raise
        finally:
            con.close()

    def snapshot_equity(
        self,
        market: str,
        trade_date: str,
        latest_prices: dict[str, float],
    ) -> dict[str, float]:
        m = str(market).upper()
        cash = self.get_cash(m)
        positions = self.get_positions(m)
        mv = 0.0
        cost_basis = 0.0
        for (_pm, sym), pos in positions.items():
            px = float(latest_prices.get(sym, pos["avg_cost"]))
            mv += pos["qty"] * px
            cost_basis += pos["qty"] * pos["avg_cost"]
        unrealized = round(mv - cost_basis, 4)
        total = round(cash + mv, 4)
        con = self._connect()
        try:
            con.execute(
                """INSERT OR REPLACE INTO equity_curve(
                    market, trade_date, cash, market_value, total_equity, unrealized_pnl
                ) VALUES(?,?,?,?,?,?)""",
                (m, str(trade_date)[:10], round(cash, 4), round(mv, 4), total, unrealized),
            )
        finally:
            con.close()
        return {
            "cash": round(cash, 4),
            "market_value": round(mv, 4),
            "total_equity": total,
            "unrealized_pnl": unrealized,
        }

    def export_csv(self, outdir: str | Path) -> dict[str, str]:
        out = Path(outdir)
        out.mkdir(parents=True, exist_ok=True)
        files = {
            "accounts": ("SELECT * FROM accounts ORDER BY market", "paper_accounts.csv"),
            "positions": ("SELECT * FROM positions ORDER BY market, symbol", "paper_positions.csv"),
            "position_lots": ("SELECT * FROM position_lots ORDER BY market, symbol, acquired_date, id", "paper_position_lots.csv"),
            "orders": ("SELECT * FROM orders ORDER BY id", "paper_orders.csv"),
            "equity_curve": ("SELECT * FROM equity_curve ORDER BY market, trade_date", "paper_equity_curve.csv"),
        }
        paths: dict[str, str] = {}
        con = self._connect()
        try:
            for key, (query, fname) in files.items():
                fp = out / fname
                pd.read_sql_query(query, con).to_csv(fp, index=False, encoding="utf-8-sig")
                paths[key] = str(fp)
        finally:
            con.close()
        return paths
