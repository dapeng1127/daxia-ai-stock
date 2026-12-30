"""Isolated CN/US offline SQLite paper trading ledger (R4 simulated lifecycle).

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
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import sqlite3
from pathlib import Path
from typing import Any
import pandas as pd

from daxia.trading_calendar import CalendarCoverageError, is_trading_day, next_trading_day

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
-- Keep filled orders in the existing orders table; pending lifecycle audit
-- is separate to preserve legacy exports and executed-order semantics.
CREATE TABLE IF NOT EXISTS paper_order_requests (
    client_order_id TEXT PRIMARY KEY,
    trade_date TEXT NOT NULL,
    market TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    qty REAL NOT NULL,
    reference_price REAL NOT NULL,
    fill_price REAL NOT NULL,
    slippage_bps REAL NOT NULL,
    commission REAL NOT NULL,
    stamp_duty REAL NOT NULL,
    cash_required REAL NOT NULL,
    proceeds REAL NOT NULL,
    reason TEXT,
    status TEXT NOT NULL CHECK(status IN ('PENDING','FILLED','CANCELED')),
    closed_date TEXT
);
CREATE INDEX IF NOT EXISTS paper_requests_market_status
    ON paper_order_requests(market, status);
CREATE TABLE IF NOT EXISTS paper_order_lot_reservations (
    client_order_id TEXT NOT NULL,
    lot_id INTEGER NOT NULL,
    qty REAL NOT NULL CHECK(qty > 0),
    PRIMARY KEY (client_order_id, lot_id)
);
CREATE INDEX IF NOT EXISTS paper_reserved_lot
    ON paper_order_lot_reservations(lot_id);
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


# Four decimal places for money (legacy ledger convention), eight for
# quotes/shares. Decimal calculations avoid cumulative binary-float drift.
_MONEY = Decimal("0.0001")
_SHARE = Decimal("0.00000001")
_MAX_MONEY = Decimal("10000000000")  # keep SQLite REAL round-trip safe at 4dp


def _decimal(value: Any) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("boolean is not a numeric order input")
    d = Decimal(str(value))
    if not d.is_finite():
        raise ValueError("non-finite numeric input")
    return d


def _money(value: Decimal) -> Decimal:
    return value.quantize(_MONEY, rounding=ROUND_HALF_UP)


def _quantity(value: Any) -> Decimal:
    d = _decimal(value)
    if d <= 0 or d > _MAX_MONEY or d.quantize(_SHARE) != d:
        raise ValueError("quantity must be positive, supported precision <= 8 decimal places")
    return d


def _cash_number(value: Any) -> Decimal:
    d = _decimal(value)
    if abs(d) > _MAX_MONEY:
        raise ValueError("amount exceeds supported ledger precision")
    return _money(d)


def _valid_day(value: Any) -> str:
    return date.fromisoformat(str(value)[:10]).isoformat()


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
            "slippage_bps_cn": float(pt.get("slippage_bps_cn", 0.0)),
            "slippage_bps_us": float(pt.get("slippage_bps_us", 0.0)),
            "cn_t_plus_1": bool(pt.get("cn_t_plus_1", True)),
            "cn_lot_size": int(pt.get("cn_lot_size", 100)),
            "us_lot_size": int(pt.get("us_lot_size", 1)),
            "allow_cn_odd_lot_full_liquidation": bool(pt.get("allow_cn_odd_lot_full_liquidation", True)),
        }
        for key in ("slippage_bps_cn", "slippage_bps_us"):
            value = _decimal(self.cfg[key])
            if not 0 <= value < 10000:
                raise ValueError(f"{key} must be finite and in [0, 10000)")
        for key in ("commission_rate_cn", "stamp_duty_sell_cn", "commission_rate_us"):
            if not 0 <= _decimal(self.cfg[key]) < 1:
                raise ValueError(f"{key} must be finite and in [0, 1)")
        if _decimal(self.cfg["commission_rate_cn"]) + _decimal(self.cfg["stamp_duty_sell_cn"]) >= 1:
            raise ValueError("CN combined sell fees must be below 100%")
        for key in ("initial_cash_cny", "initial_cash_usd"):
            if _cash_number(self.cfg[key]) < 0:
                raise ValueError(f"{key} cannot be negative")
        if self.cfg["cn_lot_size"] <= 0:
            raise ValueError("cn_lot_size must be positive")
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
            # Additive migration only; no old fill is repriced or reinterpreted.
            columns = {r[1] for r in con.execute("PRAGMA table_info(orders)")}
            if "reference_price" not in columns:
                con.execute("ALTER TABLE orders ADD COLUMN reference_price REAL")
            if "slippage_bps" not in columns:
                con.execute("ALTER TABLE orders ADD COLUMN slippage_bps REAL")
            for market, currency, init_cash in (
                ("CN", "CNY", self.cfg["initial_cash_cny"]),
                ("US", "USD", self.cfg["initial_cash_usd"]),
            ):
                row = con.execute("SELECT market FROM accounts WHERE market=?", (market,)).fetchone()
                if row is None:
                    con.execute(
                        "INSERT INTO accounts(market, currency, initial_cash, cash, updated_at) VALUES(?,?,?,?, 'init')",
                        (market, currency, float(_cash_number(init_cash)), float(_cash_number(init_cash))),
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
        total_qty = sum((_decimal(r[0]) for r in rows), Decimal(0))
        total_cost = sum((_decimal(r[0]) * _decimal(r[1]) for r in rows), Decimal(0))
        avg_cost = total_cost / total_qty
        earliest_date = str(rows[0][2])
        con.execute(
            """INSERT INTO positions(market, symbol, qty, avg_cost, opened_date)
               VALUES(?,?,?,?,?)
               ON CONFLICT(market, symbol) DO UPDATE SET
                 qty=excluded.qty, avg_cost=excluded.avg_cost, opened_date=excluded.opened_date""",
            (market, symbol, float(total_qty), float(avg_cost), earliest_date),
        )

    def _lot_is_sellable(self, market: str, acquired_date: str, trade_date: str) -> bool:
        if str(trade_date)[:10] < str(acquired_date)[:10]:
            return False
        if market != "CN" or not self.cfg["cn_t_plus_1"]:
            return True
        sellable_from = next_trading_day(
            "CN",
            acquired_date,
            holidays=self.cn_holidays,
            cfg=self.full_cfg,
        ).isoformat()
        return str(trade_date)[:10] >= sellable_from

    def _cash_balance(self, con: sqlite3.Connection, market: str) -> Decimal:
        row = con.execute("SELECT cash FROM accounts WHERE market=?", (market,)).fetchone()
        if row is None:
            raise ValueError(f"Unknown paper account market: {market}")
        return _cash_number(row[0])

    def _frozen_cash(self, con: sqlite3.Connection, market: str) -> Decimal:
        rows = con.execute(
            "SELECT cash_required FROM paper_order_requests "
            "WHERE market=? AND side='BUY' AND status='PENDING'", (market,)
        )
        return sum((_cash_number(row[0]) for row in rows), Decimal(0))

    def get_cash(self, market: str) -> float:
        """Total book cash (includes pending-order reserved cash)."""
        con = self._connect()
        try:
            return float(self._cash_balance(con, str(market).upper()))
        finally:
            con.close()

    def get_cash_breakdown(self, market: str) -> dict[str, float]:
        """Atomic read of total, available and frozen cash for one market."""
        con = self._connect()
        try:
            con.execute("BEGIN")
            m = str(market).upper()
            cash = self._cash_balance(con, m)
            frozen = self._frozen_cash(con, m)
            con.execute("COMMIT")
            return {"cash": float(cash), "available_cash": float(cash-frozen), "frozen_cash": float(frozen)}
        finally:
            con.close()

    def get_available_cash(self, market: str) -> float:
        return self.get_cash_breakdown(market)["available_cash"]

    def get_frozen_cash(self, market: str) -> float:
        return self.get_cash_breakdown(market)["frozen_cash"]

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

    def _sellable_lots(self, con: sqlite3.Connection, market: str, symbol: str, trade_date: str):
        rows = con.execute(
            """SELECT l.id, l.acquired_date, l.qty, l.cost_per_share,
                      COALESCE(SUM(CASE WHEN p.status='PENDING' THEN r.qty ELSE 0 END), 0)
               FROM position_lots l
               LEFT JOIN paper_order_lot_reservations r ON l.id=r.lot_id
               LEFT JOIN paper_order_requests p ON p.client_order_id=r.client_order_id
               WHERE l.market=? AND l.symbol=? AND l.qty>1e-9
               GROUP BY l.id ORDER BY l.acquired_date, l.id""", (market,symbol)
        ).fetchall()
        total = sum((_decimal(r[2]) for r in rows), Decimal(0))
        eligible = []
        for lot_id, acquired, qty, cost, reserved in rows:
            if self._lot_is_sellable(market, str(acquired), trade_date):
                q = _decimal(qty).quantize(_SHARE)
                r = _decimal(reserved).quantize(_SHARE)
                eligible.append((lot_id, q, _decimal(cost), max(Decimal(0), q-r)))
        return total, eligible

    def get_sellable_qty(self, market: str, symbol: str, trade_date: str) -> float:
        """Unreserved quantity eligible for sale at the supplied historical date."""
        con = self._connect()
        try:
            con.execute("BEGIN")
            _, lots = self._sellable_lots(con, str(market).upper(), str(symbol).upper(), _valid_day(trade_date))
            con.execute("COMMIT")
            return float(sum((r[3] for r in lots), Decimal(0)))
        finally:
            con.close()

    def get_reserved_qty(self, market: str, symbol: str) -> float:
        con = self._connect()
        try:
            rows = con.execute(
                """SELECT r.qty FROM paper_order_lot_reservations r
                   JOIN paper_order_requests p ON r.client_order_id=p.client_order_id
                   WHERE p.status='PENDING' AND p.market=? AND p.symbol=?""",
                (str(market).upper(), str(symbol).upper()),
            )
            return float(sum((_decimal(r[0]) for r in rows), Decimal(0)))
        finally:
            con.close()

    def get_positions(self, market: str | None = None) -> dict[tuple[str, str], dict[str, Any]]:
        con = self._connect()
        try:
            return self._positions_in_transaction(con, market)
        finally:
            con.close()

    def _positions_in_transaction(self, con: sqlite3.Connection, market: str | None = None
                                  ) -> dict[tuple[str, str], dict[str, Any]]:
        if market:
            rows = con.execute(
                "SELECT market, symbol, qty, avg_cost, opened_date FROM positions WHERE market=? AND qty > 1e-9",
                (str(market).upper(),),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT market, symbol, qty, avg_cost, opened_date FROM positions WHERE qty > 1e-9"
            ).fetchall()
        return {
            (str(m).upper(), str(s).upper()): {
                "qty": float(q),
                "avg_cost": float(c),
                "opened_date": str(d),
            }
            for m, s, q, c, d in rows
        }

    def _validate_execution_session(self, market: str, td: str):
        try:
            if not is_trading_day(market, td, holidays=self.cn_holidays if market == "CN" else None,
                                  cfg=self.full_cfg):
                return {"ok": False, "error": "market_closed", "market": market, "trade_date": td}
        except CalendarCoverageError:
            return {"ok": False, "error": "calendar_coverage_missing", "market": market, "trade_date": td}
        return None

    def _prepare_order(self, client_order_id, trade_date, market, symbol, side, qty, price, reason):
        cid = str(client_order_id or "").strip()
        if not cid:
            return None, {"ok": False, "error": "empty_client_order_id"}
        m, sym, side = str(market).strip().upper(), str(symbol).strip().upper(), str(side).upper()
        if m not in {"CN", "US"}:
            return None, {"ok": False, "error": f"unsupported_market:{m}"}
        if side not in {"BUY", "SELL"} or not sym:
            return None, {"ok": False, "error": "invalid_side_or_symbol"}
        try:
            td = _valid_day(trade_date)
        except (ValueError, TypeError):
            return None, {"ok": False, "error": "invalid_trade_date"}
        try:
            qty_d = _quantity(qty)
            ref = _decimal(price)
            if ref <= 0 or ref > _MAX_MONEY:
                raise ValueError("invalid price")
            ref = ref.quantize(_SHARE, rounding=ROUND_HALF_UP)
            if ref <= 0:
                raise ValueError("zero quote")
            if m == "CN":
                if qty_d != qty_d.to_integral_value():
                    return None, {"ok": False, "error": "cn_non_integer_qty"}
                lot = self.cfg["cn_lot_size"]
                if side == "BUY" and int(qty_d) % lot:
                    return None, {"ok": False, "error": f"cn_lot_size_violation:must_be_multiple_of_{lot}"}
            slip = _decimal(self.cfg["slippage_bps_cn" if m == "CN" else "slippage_bps_us"])
            multiplier = Decimal(1) + (slip if side == "BUY" else -slip) / Decimal(10000)
            fill = (ref * multiplier).quantize(_SHARE, rounding=ROUND_HALF_UP)
            if fill <= 0:
                raise ValueError("zero execution quote")
            gross = qty_d * fill
            if gross > _MAX_MONEY:
                raise ValueError("order amount exceeds precision limit")
            fee = _money(gross * _decimal(self.cfg["commission_rate_cn" if m == "CN" else "commission_rate_us"]))
            duty = _money(gross * _decimal(self.cfg["stamp_duty_sell_cn"] if m == "CN" and side == "SELL" else 0))
            cost = _money(gross + fee) if side == "BUY" else Decimal(0)
            proceeds = _money(gross - fee - duty) if side == "SELL" else Decimal(0)
            if (side == "BUY" and not 0 < cost <= _MAX_MONEY) or (side == "SELL" and not 0 < proceeds <= _MAX_MONEY):
                raise ValueError("rounded order amount outside supported range")
        except (ValueError, InvalidOperation, TypeError, OverflowError):
            return None, {"ok": False, "error": "invalid_price_or_qty"}
        return {
            "client_order_id": cid, "trade_date": td, "market": m, "symbol": sym,
            "side": side, "qty": float(qty_d), "reference_price": float(ref), "fill_price": float(fill),
            "slippage_bps": float(slip), "commission": float(fee), "stamp_duty": float(duty),
            "cash_required": float(cost), "proceeds": float(proceeds), "reason": str(reason or ""),
            "status": "PENDING", "closed_date": None,
        }, None

    def _get_request(self, con: sqlite3.Connection, cid: str) -> dict[str, Any] | None:
        cur = con.execute("SELECT * FROM paper_order_requests WHERE client_order_id=?", (cid,))
        row = cur.fetchone()
        return dict(zip((d[0] for d in cur.description), row)) if row else None

    def _place(self, con: sqlite3.Connection, order: dict[str, Any]):
        cid, m, sym, side, td = (order[k] for k in ("client_order_id","market","symbol","side","trade_date"))
        if self._get_request(con,cid) or con.execute("SELECT 1 FROM orders WHERE client_order_id=?", (cid,)).fetchone():
            return {"ok": False, "error": "duplicate_order", "client_order_id": cid}
        qty = _decimal(order["qty"])
        reservations = []
        if side == "BUY":
            cash = self._cash_balance(con, m)
            available = cash - self._frozen_cash(con, m)
            required = _cash_number(order["cash_required"])
            if available < required:
                return {"ok": False, "error": "insufficient_cash", "cash": float(available),
                        "required": float(required)}
        else:
            total, lots = self._sellable_lots(con, m, sym, td)
            eligible = sum((r[1] for r in lots), Decimal(0))
            available = sum((r[3] for r in lots), Decimal(0))
            if total + Decimal("1e-9") < qty:
                return {"ok": False, "error": "insufficient_position", "total_qty": float(total),
                        "requested_qty": float(qty)}
            if eligible < qty:
                return {"ok": False, "error": "cn_t_plus_1_violation", "total_qty": float(total),
                        "sellable_qty": float(eligible), "frozen_qty": float(total-eligible),
                        "requested_qty": float(qty)}
            if available < qty:
                return {"ok": False, "error": "insufficient_sellable_position",
                        "sellable_qty": float(available), "reserved_qty": float(eligible-available),
                        "requested_qty": float(qty)}
            if m == "CN" and int(qty) % self.cfg["cn_lot_size"]:
                if not (self.cfg["allow_cn_odd_lot_full_liquidation"] and qty == available):
                    return {"ok": False, "error": "cn_odd_lot_violation",
                            "sellable_qty": float(available), "requested_qty": float(qty)}
            remaining = qty
            for lot_id, _qty, _cost, free in lots:
                take = min(remaining, free)
                if take:
                    reservations.append((cid, lot_id, float(take)))
                    remaining -= take
                if remaining == 0:
                    break
            if remaining:
                raise RuntimeError("reservation invariant failed")
        columns = list(order)
        con.execute(
            f"INSERT INTO paper_order_requests({','.join(columns)}) VALUES({','.join('?' for _ in columns)})",
            tuple(order[k] for k in columns),
        )
        con.executemany("INSERT INTO paper_order_lot_reservations VALUES(?,?,?)", reservations)
        return {"ok": True, **order, "price_type": "SIMULATED",
                "frozen_cash": order["cash_required"], "frozen_qty": order["qty"] if side == "SELL" else 0.0}

    def submit_order(self, client_order_id: str, trade_date: str, market: str, symbol: str,
                     side: str, qty: float, price: float, reason: str = "") -> dict[str, Any]:
        """Reserve a full unfilled simulated order. Quote and fees are locked at submission.

        No matching engine or partial fills: explicitly call fill_order for all
        remaining shares, or cancel_order. Cash and lots remain booked until fill.
        """
        return self._execute(client_order_id, trade_date, market, symbol, side, qty, price, reason, immediate=False)

    def _fill(self, con: sqlite3.Connection, order: dict[str, Any], td: str) -> dict[str, Any]:
        cid, m, sym, side = (order[k] for k in ("client_order_id","market","symbol","side"))
        qty = _decimal(order["qty"])
        cash = self._cash_balance(con,m)
        realized = None
        if side == "BUY":
            cost = _cash_number(order["cash_required"])
            if cash < cost or cash - self._frozen_cash(con,m) < 0:
                return {"ok": False, "error": "insufficient_cash", "cash": float(cash), "required": float(cost)}
            new_cash = cash - cost
            con.execute(
                """INSERT INTO position_lots(market,symbol,acquired_date,qty,cost_per_share,client_order_id)
                   VALUES(?,?,?,?,?,?)""", (m,sym,td,float(qty),float(cost/qty),cid)
            )
        else:
            reserved = con.execute(
                """SELECT r.lot_id, r.qty, l.qty, l.cost_per_share,l.market,l.symbol,l.acquired_date
                   FROM paper_order_lot_reservations r LEFT JOIN position_lots l ON r.lot_id=l.id
                   WHERE r.client_order_id=? ORDER BY l.acquired_date,l.id""", (cid,)
            ).fetchall()
            if sum((_decimal(r[1]) for r in reserved), Decimal(0)) != qty:
                raise RuntimeError("missing sell reservation")
            cost_consumed = Decimal(0)
            for lot_id, take, lot_qty, lot_cost, market, symbol, acquired in reserved:
                if market != m or symbol != sym or not self._lot_is_sellable(m,str(acquired),td):
                    raise RuntimeError("invalid reserved lot")
                take, remaining = _decimal(take), _decimal(lot_qty)-_decimal(take)
                if remaining < 0:
                    raise RuntimeError("reserved position underflow")
                cost_consumed += take * _decimal(lot_cost)
                if remaining == 0:
                    con.execute("DELETE FROM position_lots WHERE id=?", (lot_id,))
                else:
                    con.execute("UPDATE position_lots SET qty=? WHERE id=?", (float(remaining),lot_id))
            proceeds = _cash_number(order["proceeds"])
            new_cash = _cash_number(cash+proceeds)
            realized = float(_money(proceeds-cost_consumed))
        self._sync_aggregate_position(con,m,sym)
        con.execute("UPDATE accounts SET cash=?,updated_at=? WHERE market=?", (float(new_cash),td,m))
        con.execute(
            """INSERT INTO orders(client_order_id,trade_date,market,symbol,side,qty,price,price_type,
                commission,stamp_duty,reason,realized_pnl,reference_price,slippage_bps)
               VALUES(?,?,?,?,?,?,?,'SIMULATED',?,?,?,?,?,?)""",
            (cid,td,m,sym,side,order["qty"],order["fill_price"],order["commission"],order["stamp_duty"],
             order["reason"],realized,order["reference_price"],order["slippage_bps"])
        )
        con.execute("DELETE FROM paper_order_lot_reservations WHERE client_order_id=?", (cid,))
        con.execute("UPDATE paper_order_requests SET status='FILLED',closed_date=? WHERE client_order_id=?", (td,cid))
        result = {"ok": True,"client_order_id": cid,"market": m,"symbol": sym,"side": side,
                  "qty": order["qty"],"price": order["fill_price"],"reference_price": order["reference_price"],
                  "slippage_bps": order["slippage_bps"],"price_type": "SIMULATED","status": "FILLED",
                  "commission": order["commission"],"stamp_duty": order["stamp_duty"]}
        if side == "BUY":
            result["total_cost"] = order["cash_required"]
        else:
            result["proceeds"] = order["proceeds"]
            result["realized_pnl"] = realized
        return result

    def _execute(self,cid,td,m,sym,side,qty,price,reason,immediate):
        order, error = self._prepare_order(cid,td,m,sym,side,qty,price,reason)
        if error:
            return error
        session_error = self._validate_execution_session(order["market"], order["trade_date"])
        if session_error:
            return session_error
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            result = self._place(con,order)
            if result["ok"] and immediate:
                result = self._fill(con,order,order["trade_date"])
            con.execute("COMMIT" if result["ok"] else "ROLLBACK")
            return result
        except Exception:
            self._safe_rollback(con)
            raise
        finally:
            con.close()

    def execute_buy(self, client_order_id: str, trade_date: str, market: str, symbol: str,
                    qty: float, price: float, reason: str = "") -> dict[str, Any]:
        """Existing immediate simulated buy API; price is reference quote before slippage."""
        return self._execute(client_order_id,trade_date,market,symbol,"BUY",qty,price,reason,immediate=True)

    def execute_sell(self, client_order_id: str, trade_date: str, market: str, symbol: str,
                     qty: float, price: float, reason: str = "") -> dict[str, Any]:
        """Existing immediate simulated sell API; price is reference quote before slippage."""
        return self._execute(client_order_id,trade_date,market,symbol,"SELL",qty,price,reason,immediate=True)

    def get_order(self, client_order_id: str) -> dict[str, Any] | None:
        con = self._connect()
        try:
            cid = str(client_order_id or "").strip()
            order = self._get_request(con,cid)
            if order:
                return order
            # Old R2/R3 executed orders are immutable, lack reference/slippage data.
            cur = con.execute("SELECT * FROM orders WHERE client_order_id=?", (cid,))
            row = cur.fetchone()
            return {**dict(zip((d[0] for d in cur.description),row)), "status":"FILLED"} if row else None
        finally:
            con.close()

    def get_pending_orders(self, market: str | None = None) -> list[dict[str, Any]]:
        con = self._connect()
        try:
            cur = con.execute("SELECT * FROM paper_order_requests WHERE status='PENDING'"
                              + (" AND market=?" if market else "") + " ORDER BY trade_date,client_order_id",
                              (str(market).upper(),) if market else ())
            keys = [d[0] for d in cur.description]
            return [dict(zip(keys,row)) for row in cur]
        finally:
            con.close()

    def _close_request(self, client_order_id, trade_date, market, cancel):
        cid = str(client_order_id or "").strip()
        if not cid:
            return {"ok":False,"error":"empty_client_order_id"}
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            order = self._get_request(con,cid)
            if not order:
                old = con.execute("SELECT market FROM orders WHERE client_order_id=?", (cid,)).fetchone()
                self._safe_rollback(con)
                if old:
                    if market is not None and str(market).upper() != old[0]:
                        return {"ok":False,"error":"market_mismatch"}
                    return {"ok":False,"error":"order_already_filled"}
                return {"ok":False,"error":"unknown_order"}
            if market is not None and str(market).upper() != order["market"]:
                self._safe_rollback(con)
                return {"ok": False,"error":"market_mismatch"}
            if order["status"] == "FILLED":
                self._safe_rollback(con)
                return {"ok":False,"error":"order_already_filled"}
            if order["status"] == "CANCELED":
                self._safe_rollback(con)
                if cancel:
                    return {"ok":True,"status":"CANCELED","client_order_id":cid,"already_cancelled":True,
                            "released_cash":0.0,"released_qty":0.0}
                return {"ok":False,"error":"order_cancelled"}
            try:
                td = _valid_day(order["trade_date"] if trade_date is None else trade_date)
                if td < order["trade_date"]:
                    raise ValueError("cannot close earlier than submit")
            except (ValueError, TypeError):
                self._safe_rollback(con)
                return {"ok":False,"error":"invalid_trade_date"}
            if cancel:
                con.execute("DELETE FROM paper_order_lot_reservations WHERE client_order_id=?", (cid,))
                con.execute("UPDATE paper_order_requests SET status='CANCELED',closed_date=? WHERE client_order_id=?", (td,cid))
                result = {"ok":True,"status":"CANCELED","client_order_id":cid,"already_cancelled":False,
                          "released_cash":order["cash_required"],"released_qty":order["qty"] if order["side"]=="SELL" else 0.0}
            else:
                session_error = self._validate_execution_session(order["market"], td)
                if session_error:
                    self._safe_rollback(con)
                    return session_error
                result = self._fill(con,order,td)
            con.execute("COMMIT" if result["ok"] else "ROLLBACK")
            return result
        except Exception:
            self._safe_rollback(con)
            raise
        finally:
            con.close()

    def cancel_order(self, client_order_id: str, trade_date: str | None = None,
                     market: str | None = None) -> dict[str, Any]:
        """Cancel pending reservation exactly once; no reversal of executed fills."""
        return self._close_request(client_order_id,trade_date,market,cancel=True)

    def fill_order(self, client_order_id: str, trade_date: str | None = None,
                   market: str | None = None) -> dict[str, Any]:
        """Execute pending order in full at its reserved simulated price/fees."""
        return self._close_request(client_order_id,trade_date,market,cancel=False)

    def snapshot_equity(
        self,
        market: str,
        trade_date: str,
        latest_prices: dict[str, float],
    ) -> dict[str, float]:
        m = str(market).upper()
        con = self._connect()
        try:
            # Reserve the writer slot before reading so a fill cannot split
            # the cash/position snapshot or publish a newer ledger first.
            con.execute("BEGIN IMMEDIATE")
            cash = float(self._cash_balance(con, m))
            positions = self._positions_in_transaction(con, m)
            mv = 0.0
            cost_basis = 0.0
            for (_pm, sym), pos in positions.items():
                px = float(latest_prices.get(sym, pos["avg_cost"]))
                mv += pos["qty"] * px
                cost_basis += pos["qty"] * pos["avg_cost"]
            unrealized = round(mv - cost_basis, 4)
            total = round(cash + mv, 4)
            con.execute(
                """INSERT OR REPLACE INTO equity_curve(
                    market, trade_date, cash, market_value, total_equity, unrealized_pnl
                ) VALUES(?,?,?,?,?,?)""",
                (m, str(trade_date)[:10], round(cash, 4), round(mv, 4), total, unrealized),
            )
            con.execute("COMMIT")
        except Exception:
            self._safe_rollback(con)
            raise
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
            # All five queries must observe one committed ledger snapshot.
            con.execute("BEGIN")
            for key, (query, fname) in files.items():
                fp = out / fname
                pd.read_sql_query(query, con).to_csv(fp, index=False, encoding="utf-8-sig")
                paths[key] = str(fp)
            con.execute("COMMIT")
        except Exception:
            self._safe_rollback(con)
            raise
        finally:
            con.close()
        return paths
