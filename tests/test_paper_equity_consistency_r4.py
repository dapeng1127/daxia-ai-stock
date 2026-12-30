"""Independent transaction consistency regression for the offline PaperBroker.
Uses two real SQLite connections and deterministic interleaving, no live broker."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import sqlite3
import sys
import tempfile
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia.paper_broker import PaperBroker
import daxia.paper_broker as broker_module

TD = "2026-06-15"
CFG = {"paper_trading": {"initial_cash_usd": 100000, "commission_rate_us": 0,
                         "slippage_bps_us": 0}}


class FastBroker(PaperBroker):
    """Only shorten the lock wait so a deterministic competing writer returns."""
    def _connect(self):
        con = super()._connect()
        con.execute("PRAGMA busy_timeout=100")
        return con


class InterleaveBroker(FastBroker):
    def __init__(self, *args, **kwargs):
        self.after_cash_read = None
        self.trace = []
        super().__init__(*args, **kwargs)

    def _connect(self):
        con = super()._connect()
        con.set_trace_callback(self.trace.append)
        return con

    def _cash_balance(self, con, market):
        cash = super()._cash_balance(con, market)
        hook, self.after_cash_read = self.after_cash_read, None
        if hook:
            hook()
        return cash


def make_brokers(db):
    # WAL specifically allows a concurrent commit during an export read
    # transaction, so coherent export proves snapshot isolation, not lockout.
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    return InterleaveBroker(db, CFG), FastBroker(db, CFG)


def concurrent_buy(writer, cid):
    def try_buy():
        try:
            return writer.execute_buy(cid, TD, "US", "AAPL", 10, 100)
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower():
                raise
            return {"blocked": True, "reason": str(exc)}
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(try_buy).result(timeout=5)


def test_equity_serializes_fill():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "paper.db"
        b, w = make_brokers(db)
        observed = []
        b.after_cash_read = lambda: observed.append(concurrent_buy(w, "race-buy"))
        got = b.snapshot_equity("US", TD, {"AAPL": 100})
        with closing(sqlite3.connect(db)) as con:
            stored = con.execute("SELECT cash,market_value,total_equity,unrealized_pnl "
                                 "FROM equity_curve WHERE market='US'").fetchone()
        print("equity interleave writer:", observed, "snapshot:", got, "stored:", stored)
        # Old code permits the fill after cash read and reports 101000.
        assert got == {"cash": 100000, "market_value": 0,
                       "total_equity": 100000, "unrealized_pnl": 0}
        assert stored == (100000, 0, 100000, 0)
        assert len(observed) == 1 and observed[0].get("blocked") is True
        assert w.get_order("race-buy") is None
        # Retrying after snapshot completes succeeds with ordinary semantics.
        fill = w.execute_buy("race-buy", TD, "US", "AAPL", 10, 100)
        assert fill["ok"] and fill["price_type"] == "SIMULATED"
        assert b.snapshot_equity("US", TD, {"AAPL": 100}) == {
            "cash": 99000, "market_value": 1000,
            "total_equity": 100000, "unrealized_pnl": 0}
        assert b.get_cash("CN") == 100000 and not b.get_positions("CN")
    print("PASS test_equity_serializes_fill")


def test_export_uses_single_snapshot_despite_concurrent_commit():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "paper.db"
        b, w = make_brokers(db)
        observed = []
        read_sql = broker_module.pd.read_sql_query

        def interleave(sql, con, *args, **kwargs):
            frame = read_sql(sql, con, *args, **kwargs)
            if "FROM accounts " in sql:
                observed.append(concurrent_buy(w, "export-buy"))
            return frame

        with patch.object(broker_module.pd, "read_sql_query", side_effect=interleave):
            paths = b.export_csv(Path(tmp) / "export")
        assert set(paths) == {"accounts", "positions", "position_lots", "orders", "equity_curve"}
        assert len(observed) == 1 and observed[0].get("ok"), observed
        assert w.get_cash("US") == 99000
        account = pd.read_csv(paths["accounts"]).query("market == 'US'").iloc[0]
        pos = pd.read_csv(paths["positions"])
        lots = pd.read_csv(paths["position_lots"])
        orders = pd.read_csv(paths["orders"])
        print("export interleave writer:", observed, "cash:", account.cash,
              "positions:", len(pos), "lots:", len(lots), "orders:", len(orders))
        # Old code reports cash from before the fill and the post-fill rows.
        # New export observes the pre-fill snapshot even though WAL writer committed.
        assert float(account.cash) == 100000
        assert pos.empty and lots.empty and orders.empty
        later = b.export_csv(Path(tmp) / "export-new")
        assert float(pd.read_csv(later["accounts"]).query("market == 'US'").iloc[0].cash) == 99000
        assert float(pd.read_csv(later["positions"]).iloc[0].qty) == 10
        assert len(pd.read_csv(later["position_lots"])) == len(pd.read_csv(later["orders"])) == 1
    print("PASS test_export_uses_single_snapshot_despite_concurrent_commit")


def test_snapshot_and_export_errors_release_transaction():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "paper.db"
        b, w = make_brokers(db)
        assert w.execute_buy("before-fault", TD, "US", "AAPL", 10, 100)["ok"]
        before = b.snapshot_equity("US", TD, {"AAPL": 100})
        with closing(sqlite3.connect(db)) as con:
            con.execute("CREATE TRIGGER fail_equity BEFORE INSERT ON equity_curve "
                        "BEGIN SELECT RAISE(ABORT,'simulated equity fault'); END")
            con.commit()
        b.trace.clear()
        try:
            b.snapshot_equity("US", TD, {"AAPL": 110})
        except sqlite3.IntegrityError as exc:
            assert "simulated equity fault" in str(exc)
        else:
            raise AssertionError("expected equity trigger failure")
        assert "ROLLBACK" in b.trace, b.trace
        with closing(sqlite3.connect(db)) as con:
            stored = con.execute("SELECT total_equity FROM equity_curve WHERE market='US'").fetchone()
            assert stored == (before["total_equity"],)
            con.execute("DROP TRIGGER fail_equity")
            con.commit()

        read_sql = broker_module.pd.read_sql_query
        def fail_second(sql, con, *args, **kwargs):
            if "FROM positions " in sql:
                raise RuntimeError("simulated export failure")
            return read_sql(sql, con, *args, **kwargs)

        b.trace.clear()
        with patch.object(broker_module.pd, "read_sql_query", side_effect=fail_second):
            try:
                b.export_csv(Path(tmp) / "failed-export")
            except RuntimeError as exc:
                assert str(exc) == "simulated export failure"
            else:
                raise AssertionError("expected export failure")
        assert "ROLLBACK" in b.trace, b.trace
        # Neither failed path leaves a lock or changes ledger balances.
        assert w.get_cash("US") == 99000
        assert w.execute_buy("after-fault", TD, "US", "AAPL", 1, 100)["ok"]
        assert w.get_cash("US") == 98900
        assert b.snapshot_equity("US", TD, {"AAPL": 100})["total_equity"] == 100000
    print("PASS test_snapshot_and_export_errors_release_transaction")


if __name__ == "__main__":
    test_equity_serializes_fill()
    test_export_uses_single_snapshot_despite_concurrent_commit()
    test_snapshot_and_export_errors_release_transaction()
