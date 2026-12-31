import json, sqlite3, sys, tempfile
from pathlib import Path
from contextlib import closing
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia.observer import (
    evaluate_annual_retention,
    get_history,
    get_pool,
    lock_annual_pattern,
    record_watch_stage,
    register_quarterly_pattern,
    update_pool,
)

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def test_migration_idempotency_guards_and_boundaries():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "legacy_obs.sqlite"
        with closing(sqlite3.connect(db)) as con, con:
            con.execute("""CREATE TABLE stock_tracking(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                market TEXT NOT NULL, symbol TEXT NOT NULL,
                first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
                current_status TEXT NOT NULL, score INTEGER NOT NULL,
                fundamental_pass INTEGER, liquidity_pass INTEGER, quarterly_pass INTEGER,
                weekly_setup INTEGER, weekly_buy INTEGER,
                last_close REAL, currency TEXT, reason TEXT,
                UNIQUE(market,symbol))""")
            con.execute("""INSERT INTO stock_tracking
                (market,symbol,first_seen,last_seen,current_status,score,
                 fundamental_pass,liquidity_pass,quarterly_pass,weekly_setup,weekly_buy,
                 last_close,currency,reason)
                VALUES('CN','600000','2024-01-01','2024-01-01','WATCH',40,0,1,0,0,0,10.0,'CNY','')""")
            con.commit()

        # 1. Forming annual pattern rejected
        assert lock_annual_pattern(db, "CN", "600000", "BULLISH_CANNON", "2026-12-31", 10.0, CFG, False)["ok"] is False

        # 2. Confirmed annual pattern latches & migrates legacy table safely
        r1 = lock_annual_pattern(db, "CN", "600000", "BULLISH_CANNON", "2025-12-31", 10.0, CFG, True)
        assert r1["ok"] is True and r1["tier"] == "SCARCE_ANNUAL"

        # 3. Duplicate lock is idempotent
        r2 = lock_annual_pattern(db, "CN", "600000", "BULLISH_CANNON", "2025-12-31", 10.0, CFG, True)
        assert r2["idempotent_noop"] is True
        assert len(get_pool(db)) == 1

        # 4. Regular scan update_pool() must NOT overwrite SCARCE_ANNUAL lock
        scan_cand = pd.DataFrame([{
            "market": "CN", "symbol": "600000", "asof": "2026-06-30", "score": 25,
            "fundamental_pass": False, "liquidity_pass": True, "quarterly_proxy_pass": False,
            "weekly_dual_setup": False, "weekly_buy_pass": False, "close": 10.2,
            "currency": "CNY", "failed_checks": "weekly_buy_pass",
        }])
        update_pool(scan_cand, db, CFG)
        row = get_pool(db).iloc[0]
        assert row["current_status"] == "SCARCE_ANNUAL"
        assert int(row["locked_by_annual_pattern"]) == 1
        assert row["tier"] == "SCARCE_ANNUAL"

        # 5. Quarterly consecutive cannon boosts priority without overriding SCARCE_ANNUAL
        q1 = register_quarterly_pattern(db, "CN", "600000", "CONSECUTIVE_CANNON", "2026-06-30", True, True)
        assert q1["locked_preserved"] is True and q1["priority_bonus"] == 150
        q2 = register_quarterly_pattern(db, "CN", "600000", "CONSECUTIVE_CANNON", "2026-06-30", True, True)
        assert q2["idempotent_noop"] is True and q2["priority_bonus"] == 150

        # 6. Watch stage transitions remain distinct from annual lock
        assert record_watch_stage(db, "CN", "600000", "2026-07-01", "WAIT_DAILY_KISS")["ok"] is True
        assert get_pool(db).iloc[0]["current_status"] == "SCARCE_ANNUAL"
        assert get_pool(db).iloc[0]["watch_stage"] == "WAIT_DAILY_KISS"

        # 7. Raw boolean bypass MUST raise TypeError
        try:
            evaluate_annual_retention(db, "CN", "600000", True, CFG)
        except TypeError:
            pass
        else:
            raise AssertionError("Raw boolean downgrade MUST raise TypeError")

        # 8. Confirmed drop 1%, 2%, 3% MUST retain; unconfirmed 4% MUST retain; confirmed 4% downgrades
        for close_val, confirmed in [(9.90, True), (9.80, True), (9.70, True), (9.60, False)]:
            bars = pd.DataFrame([{
                "date": "2026-12-31", "close": close_val, "timeframe": "Y",
                "is_confirmed": confirmed, "status": "CONFIRMED" if confirmed else "FORMING",
            }])
            res = evaluate_annual_retention(db, "CN", "600000", bars, CFG, asof="2026-12-31")
            assert res["action"] == "retained", f"Expected retained for close={close_val}, conf={confirmed}"
            assert get_pool(db).iloc[0]["current_status"] == "SCARCE_ANNUAL"

        bars_break = pd.DataFrame([{
            "date": "2026-12-31", "close": 9.60, "timeframe": "Y",
            "is_confirmed": True, "status": "CONFIRMED",
        }])
        res_brk = evaluate_annual_retention(db, "CN", "600000", bars_break, CFG, asof="2026-12-31")
        assert res_brk["action"] == "downgraded" and res_brk["new_status"] == "STRUCTURE_BROKEN"
        assert get_pool(db).iloc[0]["current_status"] == "STRUCTURE_BROKEN"
        assert int(get_pool(db).iloc[0]["locked_by_annual_pattern"]) == 0
        hist = get_history(db, "CN", "600000")
        assert set(hist["new_status"]) >= {"SCARCE_ANNUAL", "QUARTERLY_PRIORITY_BOOST", "WAIT_DAILY_KISS", "STRUCTURE_BROKEN"}
    print("PASS: test_migration_idempotency_guards_and_boundaries")


if __name__ == "__main__":
    test_migration_idempotency_guards_and_boundaries()
