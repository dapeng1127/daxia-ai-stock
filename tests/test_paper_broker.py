from contextlib import closing
import json, sqlite3, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia.paper_broker import PaperBroker

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def test_isolation_t1_lots_oddlots_idempotency_and_rollback():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "paper.sqlite"
        broker = PaperBroker(db, CFG, cn_holidays={"2026-10-01", "2026-10-02", "2026-10-05", "2026-10-06", "2026-10-07"})
        assert broker.get_cash("CN") == 100000.0
        assert broker.get_cash("US") == 100000.0

        # 1. Invalid inputs, empty id, non-integer/non-100-lot CN buys
        assert broker.execute_buy("", "2026-01-05", "CN", "600000", 100, 10.0)["error"] == "empty_client_order_id"
        assert broker.execute_buy("bad-1", "2026-01-05", "CN", "600000", 150, 10.0)["error"].startswith("cn_lot_size_violation")
        assert broker.execute_buy("bad-2", "2026-01-05", "CN", "600000", 100.5, 10.0)["error"] == "cn_non_integer_qty"
        assert broker.execute_buy("bad-3", "2026-01-05", "CN", "600000", float("nan"), 10.0)["error"] == "invalid_price_or_qty"
        assert broker.execute_buy("ord-fail", "2026-01-05", "CN", "600000", 20000, 10.0)["error"] == "insufficient_cash"

        # 2. Multi-lot T+1 regression: buy 1000 on Mon 2026-01-05, buy 500 on Tue 2026-01-06
        b1 = broker.execute_buy("ord-cn-1", "2026-01-05", "CN", "600000", 1000, 10.0)
        assert b1["ok"] is True and b1["price_type"] == "SIMULATED"
        assert broker.get_cash("US") == 100000.0  # strict isolation
        cash_after_b1 = broker.get_cash("CN")
        assert broker.execute_buy("ord-cn-1", "2026-01-05", "CN", "600000", 1000, 10.0)["error"] == "duplicate_order"
        assert broker.get_cash("CN") == cash_after_b1

        # Same-day sell blocked
        assert broker.execute_sell("ord-cn-s0", "2026-01-05", "CN", "600000", 1000, 10.5)["error"] == "cn_t_plus_1_violation"

        # Buy 500 MORE on Tue 2026-01-06: only the 1000 Mon shares are sellable today!
        assert broker.execute_buy("ord-cn-2", "2026-01-06", "CN", "600000", 500, 11.0)["ok"] is True
        assert broker.get_sellable_qty("CN", "600000", "2026-01-06") == 1000.0
        # Trying to sell 1500 or 1100 on Tue MUST fail T+1
        s_block = broker.execute_sell("ord-cn-s-blk", "2026-01-06", "CN", "600000", 1100, 12.0)
        assert s_block["error"] == "cn_t_plus_1_violation" and s_block["sellable_qty"] == 1000.0
        # Selling 1000 succeeds (FIFO consumes Mon lot @ 10.0)
        s1 = broker.execute_sell("ord-cn-s1", "2026-01-06", "CN", "600000", 1000, 12.0)
        assert s1["ok"] is True and s1["price_type"] == "SIMULATED" and s1["realized_pnl"] > 1900.0
        # Duplicate SELL order does NOT double-credit
        cash_after_s1 = broker.get_cash("CN")
        assert broker.execute_sell("ord-cn-s1", "2026-01-06", "CN", "600000", 1000, 12.0)["error"] == "duplicate_order"
        assert broker.get_cash("CN") == cash_after_s1
        # Remaining 500 shares bought Tue still frozen Tue, sellable Wed 2026-01-07
        assert broker.get_sellable_qty("CN", "600000", "2026-01-06") == 0.0
        assert broker.execute_sell("ord-cn-s2-blk", "2026-01-06", "CN", "600000", 500, 12.0)["error"] == "cn_t_plus_1_violation"
        assert broker.execute_sell("ord-cn-s2", "2026-01-07", "CN", "600000", 500, 12.0)["ok"] is True

        # 3. Weekend & CN holiday T+1: buy Fri 2026-01-09 -> blocked Sat/Sun, sellable Mon 2026-01-12
        assert broker.execute_buy("ord-fri", "2026-01-09", "CN", "000001", 100, 10.0)["ok"] is True
        assert broker.get_sellable_qty("CN", "000001", "2026-01-10") == 0.0
        assert broker.get_sellable_qty("CN", "000001", "2026-01-11") == 0.0
        assert broker.get_sellable_qty("CN", "000001", "2026-01-12") == 100.0
        # Buy 2026-09-30 -> blocked during 2026-10-01..07 holiday, sellable 2026-10-08
        assert broker.execute_buy("ord-hol", "2026-09-30", "CN", "000002", 100, 10.0)["ok"] is True
        assert broker.get_sellable_qty("CN", "000002", "2026-10-02") == 0.0
        assert broker.get_sellable_qty("CN", "000002", "2026-10-08") == 100.0

        # 4. A-share odd-lot liquidation via legacy position migration (150 bonus-adjusted shares)
        with closing(sqlite3.connect(db)) as con, con:
            con.execute(
                "INSERT INTO positions(market,symbol,qty,avg_cost,opened_date) VALUES('CN','300750',150,20.0,'2026-01-02')"
            )
            con.commit()
        broker_mig = PaperBroker(db, CFG)  # triggers auto-migration into position_lots
        assert broker_mig.get_sellable_qty("CN", "300750", "2026-01-05") == 150.0
        # Partial odd-lot sells rejected
        assert broker_mig.execute_sell("odd-bad-1", "2026-01-05", "CN", "300750", 120, 21.0)["error"] == "cn_odd_lot_violation"
        assert broker_mig.execute_sell("odd-bad-2", "2026-01-05", "CN", "300750", 30, 21.0)["error"] == "cn_odd_lot_violation"
        # Selling 100 leaves 50, then full liquidation of 50 succeeds!
        assert broker_mig.execute_sell("odd-ok-1", "2026-01-05", "CN", "300750", 100, 21.0)["ok"] is True
        assert broker_mig.execute_sell("odd-bad-3", "2026-01-05", "CN", "300750", 30, 21.0)["error"] == "cn_odd_lot_violation"
        assert broker_mig.execute_sell("odd-ok-2", "2026-01-05", "CN", "300750", 50, 21.0)["ok"] is True

        # 5. US account buy/sell same day allowed, isolated from CN, equity snapshot & CSV export
        assert broker_mig.execute_buy("ord-us-1", "2026-01-05", "US", "AAPL", 10, 200.0)["ok"] is True
        snap = broker_mig.snapshot_equity("US", "2026-01-06", {"AAPL": 210.0})
        assert snap["unrealized_pnl"] > 0
        paths = broker_mig.export_csv(Path(tmp) / "exports")
        assert len(paths) == 5 and all(Path(p).is_file() for p in paths.values())

        # 6. SQLite transaction rollback test (fault injected during order INSERT)
        cash_before = broker_mig.get_cash("US")
        lots_before = len(broker_mig.get_lots("US"))
        with closing(sqlite3.connect(db)) as con, con:
            con.execute("CREATE TRIGGER fail_orders BEFORE INSERT ON orders BEGIN SELECT RAISE(ABORT, 'simulated_disk_fault'); END")
            con.commit()
        try:
            broker_mig.execute_buy("ord-tx-fail", "2026-01-06", "US", "MSFT", 5, 400.0)
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("Expected IntegrityError from fault trigger")
        assert broker_mig.get_cash("US") == cash_before
        assert len(broker_mig.get_lots("US")) == lots_before
    print("PASS: test_isolation_t1_lots_oddlots_idempotency_and_rollback")


if __name__ == "__main__":
    test_isolation_t1_lots_oddlots_idempotency_and_rollback()
