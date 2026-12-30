"""R4 independent offline checks for simulated order lifecycle and slippage."""
import json
from contextlib import closing
import sqlite3
import sys
import tempfile
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia.paper_broker import PaperBroker

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
TD = "2026-06-15"
NEXT = "2026-06-16"


def test_slippage_cn_us_direction_cost_and_fifo():
    cfg=deepcopy(CFG)
    cfg["paper_trading"]["slippage_bps_cn"]=50
    cfg["paper_trading"]["slippage_bps_us"]=200
    with tempfile.TemporaryDirectory() as tmp:
        b=PaperBroker(Path(tmp)/"paper.db",cfg)
        a=b.execute_buy("CNbuy",TD,"CN","600000",100,10)
        assert a["ok"] and a["price"]==10.05 and a["reference_price"]==10 and a["slippage_bps"]==50
        assert a["commission"]==.5025 and a["total_cost"]==1005.5025
        assert b.get_cash("CN")==98994.4975
        assert abs(b.get_positions("CN")[("CN","600000")]["avg_cost"]-10.055025)<1e-11
        assert b.get_cash("US")==100000
        s=b.execute_sell("CNsell",NEXT,"CN","600000",100,11)
        assert s["ok"] and s["price"]==10.945 and s["commission"]==.5473 and s["stamp_duty"]==1.0945
        assert s["proceeds"]==1092.8582 and s["realized_pnl"]==87.3557
        assert b.get_cash("CN")==100087.3557
        a=b.execute_buy("USbuy",TD,"US","AAPL",2.5,20)
        assert a["ok"] and a["price"]==20.4 and a["commission"]==.0255 and a["total_cost"]==51.0255
        s=b.execute_sell("USsell",TD,"US","AAPL",2.5,21)
        assert s["ok"] and s["price"]==20.58 and s["stamp_duty"]==0 and s["commission"]==.0257
        assert s["proceeds"]==51.4243 and s["realized_pnl"]==.3988
        assert b.get_cash("US")==100000.3988 and not b.get_positions()
        assert b.get_cash("CN")==100087.3557
        with closing(sqlite3.connect(b.db_path)) as con, con:
            assert con.execute("SELECT price,reference_price,slippage_bps,price_type FROM orders WHERE client_order_id='CNbuy'").fetchone()==(10.05,10,50,"SIMULATED")
    print("PASS: test_slippage_cn_us_direction_cost_and_fifo")


def test_buy_reservations_restart_cancel_fill():
    with tempfile.TemporaryDirectory() as tmp:
        db=Path(tmp)/"paper.db"; b=PaperBroker(db,CFG)
        p=b.submit_order("buy1",TD,"CN","600000","BUY",1000,10)
        cost=p["cash_required"]
        assert p["ok"] and p["status"]=="PENDING" and cost==10010.0025
        assert b.get_cash("CN")==100000 and b.get_available_cash("CN")==89989.9975
        assert b.get_frozen_cash("CN")==cost and b.get_frozen_cash("US")==0
        assert not b.get_positions() and len(b.get_pending_orders("CN"))==1
        assert b.snapshot_equity("CN",TD,{})["total_equity"]==100000  # frozen cash stays an asset
        assert b.execute_buy("buy1",TD,"US","AAPL",1,10)["error"]=="duplicate_order"
        assert b.execute_buy("spend",TD,"CN","600000",9000,10)["error"]=="insufficient_cash"
        assert b.get_order("spend") is None
        b=PaperBroker(db,CFG)
        assert b.get_frozen_cash("CN")==cost
        assert b.cancel_order("buy1",market="US")["error"]=="market_mismatch"
        assert b.cancel_order("unknown")["error"]=="unknown_order"
        assert b.cancel_order("buy1","2026-01-01")["error"]=="invalid_trade_date"
        assert b.get_frozen_cash("CN")==cost
        done=b.cancel_order("buy1",market="CN")
        assert done["ok"] and done["released_cash"]==cost and done["status"]=="CANCELED"
        again=b.cancel_order("buy1",market="CN")
        assert again["ok"] and again["already_cancelled"] and again["released_cash"]==0
        assert b.get_cash_breakdown("CN")=={"cash":100000,"available_cash":100000,"frozen_cash":0}
        assert b.fill_order("buy1")["error"]=="order_cancelled"
        assert b.submit_order("buy1",TD,"CN","600000","BUY",1000,10)["error"]=="duplicate_order"
        p=b.submit_order("buy2",TD,"CN","600001","BUY",100,10)
        cost=p["cash_required"]
        assert b.fill_order("buy2",NEXT)["ok"] and b.get_frozen_cash("CN")==0
        assert b.get_cash("CN")==100000-cost
        assert b.get_lots("CN","600001")[0]["acquired_date"]==NEXT
        assert b.get_sellable_qty("CN","600001",NEXT)==0
        pre=b.get_cash("CN")
        assert b.fill_order("buy2")["error"]=="order_already_filled"
        assert b.cancel_order("buy2")["error"]=="order_already_filled"
        assert b.get_cash("CN")==pre
    print("PASS: test_buy_reservations_restart_cancel_fill")


def test_sell_reservations_lot_fifo_rollback_and_isolation():
    with tempfile.TemporaryDirectory() as tmp:
        db=Path(tmp)/"paper.db"; b=PaperBroker(db,CFG)
        assert b.execute_buy("first",TD,"CN","600000",100,10)["ok"]
        assert b.execute_buy("second",NEXT,"CN","600000",200,12)["ok"]
        assert b.submit_order("blocked",NEXT,"CN","600000","SELL",200,15)["error"]=="cn_t_plus_1_violation"
        req=b.submit_order("reserve",NEXT,"CN","600000","SELL",100,15)
        assert req["ok"] and req["frozen_qty"]==100
        assert b.get_reserved_qty("CN","600000")==100 and b.get_sellable_qty("CN","600000",NEXT)==0
        assert b.execute_sell("oversell",NEXT,"CN","600000",100,15)["error"]=="insufficient_sellable_position"
        assert b.get_reserved_qty("US","600000")==0 and b.get_cash("US")==100000
        # On next eligible date the second lot can sell, without consuming first reserved lot.
        other=b.execute_sell("other","2026-06-17","CN","600000",100,16)
        assert other["ok"]
        lots=b.get_lots("CN","600000")
        assert [l["client_order_id"] for l in lots]==["first","second"] and [l["qty"] for l in lots]==[100,100]
        prev_cash=b.get_cash("CN")
        b=PaperBroker(db,CFG)
        assert b.get_reserved_qty("CN","600000")==100
        with closing(sqlite3.connect(db)) as con, con:
            con.execute("CREATE TRIGGER fail_fill BEFORE INSERT ON orders BEGIN SELECT RAISE(ABORT,'disk_fault'); END")
        try:
            b.fill_order("reserve","2026-06-17")
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("fault injection did not raise")
        assert b.get_cash("CN")==prev_cash and b.get_reserved_qty("CN","600000")==100
        assert b.get_order("reserve")["status"]=="PENDING"
        assert [l["qty"] for l in b.get_lots("CN","600000")]==[100,100]
        with closing(sqlite3.connect(db)) as con, con:
            con.execute("DROP TRIGGER fail_fill")
        # Failing the status update must restore the lot reservation deleted earlier.
        with closing(sqlite3.connect(db)) as con, con:
            con.execute("""CREATE TRIGGER fail_cancel BEFORE UPDATE ON paper_order_requests
                WHEN NEW.status='CANCELED' BEGIN SELECT RAISE(ABORT,'cancel_fault'); END""")
        try:
            b.cancel_order("reserve","2026-06-17")
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("cancel fault injection did not raise")
        assert b.get_order("reserve")["status"]=="PENDING" and b.get_reserved_qty("CN","600000")==100
        assert b.get_cash("CN")==prev_cash
        with closing(sqlite3.connect(db)) as con, con:
            con.execute("DROP TRIGGER fail_cancel")
        assert b.cancel_order("reserve","2026-06-17")["released_qty"]==100
        assert b.get_sellable_qty("CN","600000","2026-06-17")==200 and b.get_reserved_qty("CN","600000")==0
        assert b.cancel_order("reserve")["released_qty"]==0
        s=b.submit_order("all","2026-06-17","CN","600000","SELL",200,17)
        assert s["ok"] and b.fill_order("all")["ok"] and not b.get_positions()
        assert b.get_reserved_qty("CN","600000")==0 and b.get_cash("US")==100000
    print("PASS: test_sell_reservations_lot_fifo_rollback_and_isolation")


def test_concurrency_and_precision_invalid_config():
    cfg=deepcopy(CFG)
    cfg["paper_trading"]["initial_cash_usd"]=100
    cfg["paper_trading"]["slippage_bps_us"]=0
    with tempfile.TemporaryDirectory() as tmp:
        db=Path(tmp)/"paper.db"; b=PaperBroker(db,cfg)
        def order(i): return b.submit_order(f"o{i}",TD,"US","AAPL","BUY",1,60)
        with ThreadPoolExecutor(max_workers=5) as pool:
            results=list(pool.map(order,range(5)))
        assert sum(x["ok"] for x in results)==1
        assert sum(x.get("error")=="insufficient_cash" for x in results)==4
        order_id=next(x["client_order_id"] for x in results if x["ok"])
        def cancel(_): return b.cancel_order(order_id)
        with ThreadPoolExecutor(max_workers=5) as pool:
            cancels=list(pool.map(cancel,range(5)))
        assert all(x["ok"] for x in cancels) and sum(not x["already_cancelled"] for x in cancels)==1
        assert sum(x["released_cash"] for x in cancels)==60.03
        assert b.get_cash_breakdown("US")=={"cash":100,"available_cash":100,"frozen_cash":0}
        assert b.submit_order("race",TD,"US","AAPL","BUY",1,10)["ok"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(b.cancel_order,"race")
            f=pool.submit(b.fill_order,"race")
            outcomes=[a.result(),f.result()]
        assert sum(x["ok"] for x in outcomes)==1 and b.get_frozen_cash("US")==0
        if b.get_order("race")["status"]=="FILLED":
            assert b.get_cash("US")==89.995
            assert b.execute_sell("race-close",TD,"US","AAPL",1,10)["ok"]
        else:
            assert b.get_cash("US")==100
        assert b.execute_buy("frac",TD,"US","AAPL",1.23456789,10)["ok"]
        assert b.get_sellable_qty("US","AAPL",TD)==1.23456789
        assert b.execute_sell("frac-s",TD,"US","AAPL",1.23456789,10)["ok"]
        assert not b.get_positions("US")
        for i,(qty,price) in enumerate([(1,float("nan")),(float("inf"),1),(0,1),(1,0),(1e-9,10),(True,10),(1,True),(1,1e-12),(1e20,1)]):
            assert b.execute_buy(f"bad{i}",TD,"US","AAPL",qty,price)["error"]=="invalid_price_or_qty"
        pre=b.get_cash("US")
        assert b.submit_order("blank",TD,"US","","BUY",1,10)["error"]=="invalid_side_or_symbol"
        assert b.execute_buy("bad-day","not-date","US","MSFT",1,10)["error"]=="invalid_trade_date"
        assert b.get_cash("US")==pre
        for value in [-1,10000,float("nan"),float("inf")]:
            malformed=deepcopy(cfg); malformed["paper_trading"]["slippage_bps_us"]=value
            try:
                PaperBroker(db,malformed)
            except ValueError:
                pass
            else:
                raise AssertionError("unsafe slippage accepted")
    print("PASS: test_concurrency_and_precision_invalid_config")


def test_old_fills_migration_no_repricing():
    with tempfile.TemporaryDirectory() as tmp:
        db=Path(tmp)/"paper.db"
        with closing(sqlite3.connect(db)) as con, con:
            con.execute("""CREATE TABLE orders (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  client_order_id TEXT UNIQUE NOT NULL, trade_date TEXT NOT NULL, market TEXT NOT NULL,
                  symbol TEXT NOT NULL, side TEXT NOT NULL,qty REAL NOT NULL,price REAL NOT NULL,
                  price_type TEXT NOT NULL DEFAULT 'SIMULATED',commission REAL NOT NULL,
                  stamp_duty REAL NOT NULL DEFAULT 0.0,reason TEXT,realized_pnl REAL)""")
            con.execute("""INSERT INTO orders(client_order_id,trade_date,market,symbol,side,qty,price,
                        price_type,commission) VALUES('r3','2026-06-15','US','AAPL','BUY',1,10,'SIMULATED',.005)""")
        b=PaperBroker(db,CFG)
        assert b.get_order("r3")["price"]==10 and b.get_order("r3")["reference_price"] is None
        assert b.get_order("r3")["slippage_bps"] is None and b.get_order("r3")["status"]=="FILLED"
        assert b.cancel_order("r3")["error"]=="order_already_filled"
        assert b.submit_order("r3",TD,"US","AAPL","BUY",1,10)["error"]=="duplicate_order"
        assert len(b.export_csv(Path(tmp)/"exports"))==5
        b=PaperBroker(db,CFG)
        assert b.get_order("r3")["price"]==10
    print("PASS: test_old_fills_migration_no_repricing")


def test_execution_rejects_closed_and_unknown_sessions():
    with tempfile.TemporaryDirectory() as tmp:
        b = PaperBroker(Path(tmp)/"paper.db", CFG)
        before = b.get_cash_breakdown("CN")
        assert b.execute_buy("closed-cn","2027-01-01","CN","600000",100,10)["error"] == "market_closed"
        assert b.submit_order("unknown-cn","2099-01-05","CN","600000","BUY",100,10)["error"] == "calendar_coverage_missing"
        assert b.get_cash_breakdown("CN") == before
        assert b.get_order("closed-cn") is None and b.get_order("unknown-cn") is None
        assert b.execute_buy("closed-us","2026-11-26","US","AAPL",1,10)["error"] == "market_closed"
        assert b.submit_order("pending-cn","2026-12-31","CN","600000","BUY",100,10)["ok"]
        frozen = b.get_cash_breakdown("CN")
        assert b.fill_order("pending-cn","2027-01-01")["error"] == "market_closed"
        assert b.fill_order("pending-cn","2099-01-05")["error"] == "calendar_coverage_missing"
        assert b.get_cash_breakdown("CN") == frozen and b.get_order("pending-cn")["status"] == "PENDING"
        assert b.cancel_order("pending-cn","2027-01-01")["ok"]
        assert b.get_cash_breakdown("CN") == before
    print("PASS: closed/unknown session no fill or mutation; pending remains cancellable")


if __name__ == "__main__":
    test_slippage_cn_us_direction_cost_and_fifo()
    test_buy_reservations_restart_cancel_fill()
    test_sell_reservations_lot_fifo_rollback_and_isolation()
    test_concurrency_and_precision_invalid_config()
    test_old_fills_migration_no_repricing()
    test_execution_rejects_closed_and_unknown_sessions()
