"""Synthetic data only: date storage regression and immutable migration contract."""
from contextlib import closing
from datetime import date
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pandas as pd

from daxia import alerts as A, observer as O, market_data as M, market_fetch as F
from daxia.db_migration_r4 import migrate_snapshot, sha256_file
from daxia.symbol_identity import legacy_identity_gate

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
FILES = ("market_data.sqlite3", "observation_pool.sqlite3", "alerts.sqlite3")

def reject(fn, exc=ValueError):
    try:
        fn()
    except exc:
        pass
    else:
        raise AssertionError("invalid action not rejected")

def insert_bar(con, symbol, day, price):
    con.execute("""INSERT INTO daily_bars
        (market,symbol,date,open,high,low,close,volume,currency,adjustment,source)
        VALUES('CN',?,?,?,?,?,?,100,'CNY','fixture','SYNTHETIC')""",
        (symbol, day, price, price+1, price-1, price))

def date_guard_tests(tmp):
    db=tmp/"dates.sqlite3"
    invalid = ["<bound method NDFrame.asof>", "2026-02-30", "2026-06-30T00:00:00",
               20260630, None, pd.Series([1]).asof]
    for value in invalid:
        reject(lambda: O.lock_annual_pattern(db,"CN","000011","FIXTURE",value,10,CFG))
        reject(lambda: O.register_quarterly_pattern(db,"CN","000011","FIXTURE",value))
        reject(lambda: O.record_watch_stage(db,"CN","000011",value,"WAIT_DAILY_KISS"))
        assert not db.exists(), "rejected write creates no database"
    for value in ["11", "１２３４５６"]:
        reject(lambda: O.lock_annual_pattern(db,"CN",value,"FIXTURE","2026-06-30",10,CFG))
        reject(lambda: O.register_quarterly_pattern(db,"CN",value,"FIXTURE","2026-06-30"))
        reject(lambda: O.record_watch_stage(db,"CN",value,"2026-06-30","WAIT_DAILY_KISS"))
        assert not db.exists()
    O.lock_annual_pattern(db,"CN","000011","FIXTURE",date(2025,12,31),10,CFG)
    O.register_quarterly_pattern(db,"CN","000011","FIXTURE",pd.Timestamp("2026-06-30"))
    O.record_watch_stage(db,"CN","000011",date(2026,7,1),"WAIT_DAILY_KISS")
    with closing(sqlite3.connect(db)) as c, c:
        actual=c.execute("SELECT first_seen,last_seen,typeof(first_seen),typeof(last_seen) FROM stock_tracking").fetchone()
        assert actual==("2025-12-31","2026-07-01","text","text"),actual
        hist=c.execute("SELECT asof,typeof(asof) FROM status_history ORDER BY id").fetchall()
        assert hist==[("2025-12-31","text"),("2026-06-30","text"),("2026-07-01","text")],hist
    before=sha256_file(db)
    reject(lambda: O.record_watch_stage(db,"CN","000011",invalid[0],"WAIT_DAILY_KISS"))
    assert sha256_file(db)==before
    print("PASS new storage entry guards: invalid dates/identifiers before opening; valid inputs persist ISO TEXT; no mutation on rejected update")

def make_legacy(src):
    src.mkdir()
    with closing(M.connect(src/FILES[0])) as c, c:
        for m,s,n in [("CN","59",None),("CN","000059","CONFLICT"),
                      ("CN","000031",None),("CN","000011","NAMED FIXTURE"),
                      ("US","ABCD","US FIXTURE")]:
            c.execute("INSERT INTO symbol_master(market,symbol,company_name,currency,active) VALUES(?,?,?,?,1)",
                      (m,s,n,"CNY" if m=="CN" else "USD"))
        for symbol,day,p in [("59","2026-06-30",10),("000059","2026-06-30",20),
                             ("000031","2026-06-30",30),("000011","2026-06-30",40),
                             ("000011","invalid date",40)]:
            insert_bar(c,symbol,day,p)
        c.execute("INSERT INTO import_log(filename,rows_received) VALUES('synthetic',5)")
    with closing(O.connect(src/FILES[1])) as pool, pool:
        bad="<bound method NDFrame.asof>"
        pool.execute("INSERT INTO stock_tracking(market,symbol,first_seen,last_seen,current_status,score) VALUES(?,?,?,?,?,?)",
                     ("CN","000011",bad,bad,"TECHNICAL_SIGNAL",99))
        pool.execute("INSERT INTO status_history(market,symbol,asof,new_status,score) VALUES(?,?,?,?,?)",
                     ("CN","000011",bad,"TECHNICAL_SIGNAL",99))
    with closing(A.connect_alerts(src/FILES[2])) as alert, alert:
        cur=alert.execute(
            "INSERT INTO signal_events(market,symbol,signal_date,signal_type,score,status) VALUES(?,?,?,?,?,?)",
            ("CN","000011",bad,"FIXTURE",99,"TECHNICAL_SIGNAL"))
        alert.execute("INSERT INTO notification_log(event_id,channel,status) VALUES(?,?,?)",(cur.lastrowid,"email","disabled"))

def migration_tests(tmp):
    old=tmp/"legacy";new=tmp/"new"
    make_legacy(old)
    before={name:sha256_file(old/name) for name in FILES}
    s=migrate_snapshot(old,new)
    assert s["source_sha256"]==before and s["source_hashes_unchanged"]
    assert s["candidate_master_by_market"]==[["CN",1],["US",1]]
    assert s["candidate_bars_by_market"]==[["CN",1,1,"2026-06-30","2026-06-30"]]
    assert s["persistent_quarantined_identity_keys"]==3
    assert s["operational_gate_eligible_masters"]==s["operational_gate_eligible_bars"]==0
    assert s["candidate_observations"]==s["candidate_alerts"]==s["candidate_notifications"]==0
    assert (new/"AUDIT_ONLY.txt").exists() and not (new/"INCOMPLETE_DO_NOT_USE.txt").exists()
    assert {name:sha256_file(old/name) for name in FILES}==before
    with closing(sqlite3.connect(new/"migration_ledger.sqlite3")) as c, c:
        # All user rows (including old derived alerts and import logs) have a disposition.
        assert c.execute("SELECT COUNT(*) FROM row_disposition").fetchone()==(15,)
        assert sum(s["source_counts"].values())==15
        assert c.execute("SELECT COUNT(*) FROM row_disposition WHERE disposition='QUARANTINED_ARCHIVE_ONLY'").fetchone()==(7,)
        assert c.execute("SELECT COUNT(*) FROM row_disposition WHERE disposition='LEGACY_ARCHIVE_ONLY'").fetchone()==(5,)
        assert c.execute("SELECT COUNT(*) FROM row_disposition WHERE disposition='STAGED_EXTERNAL_IDENTITY_PENDING'").fetchone()==(3,)
        # Original row hash can be reproduced from the immutable source by exact key.
        with closing(sqlite3.connect(old/FILES[0])) as master, master:
            master.row_factory=sqlite3.Row
            raw=dict(master.execute("SELECT * FROM symbol_master WHERE market='CN' AND symbol='59'").fetchone())
        h=hashlib.sha256(json.dumps(raw,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
        assert c.execute("SELECT source_row_sha256 FROM row_disposition WHERE source_table='symbol_master' AND source_key_json=?",
                         (json.dumps(["CN","59"],separators=(",",":")),)).fetchone()==(h,)
    # Read the staging database using production gate and test that discovery-like
    # registration cannot silently re-enable a quarantined identity.
    clone=tmp/"mutations.sqlite3";shutil.copyfile(new/FILES[0],clone)
    with closing(M.connect(clone)) as con, con:
        blocked,_=legacy_identity_gate(con)
        assert set(blocked)=={("CN","59"),("CN","000059"),("CN","000031"),("CN","000011"),("US","ABCD")}
        assert "OVERLAP_CONFLICT" in blocked[("CN","000059")]
        assert "外部证券身份核验未完成" in blocked[("CN","000011")]
        con.execute("INSERT INTO symbol_master(market,symbol,company_name,active) VALUES('CN','000059','RE-REGISTERED',1)")
    assert not F._symbols(str(clone)), "no operational update list while identities pending"
    frame=pd.DataFrame([dict(market="CN",symbol="000059",date="2026-07-01",
                             open=20,high=21,low=19,close=20,volume=100,source="SYNTHETIC")])
    csv=tmp/"incoming.csv";frame.to_csv(csv,index=False)
    reject(lambda:M.import_csv(csv,clone))
    assert M.load_daily(clone).empty, "no operational bars while identities pending"
    assert set(M.load_daily(clone,include_quarantined=True).symbol)=={"000011"}
    for symbol in ("000011", "600999"):
        frame["symbol"]=symbol
        frame.to_csv(csv,index=False)
        reject(lambda:M.import_csv(csv,clone))
    # Provider discovery must be rejected before any provider import/request.
    for market in ("CN", "US"):
        reject(lambda:F.discover_and_register_symbols(str(clone),market))
        t=F.update_existing_symbols(str(clone),market_filter=market,
                                    max_symbols=100, resume_batch=True)
        assert t["attempted_symbols"]==0 and "外部证券身份核验未完成" in t["message"]
    # Even an externally inserted, unseen key cannot bypass the production gate.
    with closing(M.connect(clone)) as con, con:
        con.execute("INSERT INTO symbol_master(market,symbol,company_name) VALUES('CN','600999','UNVERIFIED')")
    assert not F._symbols(str(clone)) and M.load_daily(clone).empty
    frozen_digests={name:sha256_file(new/name) for name in (*FILES,"migration_ledger.sqlite3")}
    assert frozen_digests==s["candidate_db_sha256"]
    reject(lambda:migrate_snapshot(old,new),FileExistsError)
    reject(lambda:migrate_snapshot(old,old/"nested"))
    assert {name:sha256_file(new/name) for name in frozen_digests}==frozen_digests
    (old/(FILES[0]+"-wal")).write_bytes(b"fixture")
    reject(lambda:migrate_snapshot(old,tmp/"sidecar_rejected"))
    assert not (tmp/"sidecar_rejected").exists()
    (old/(FILES[0]+"-wal")).unlink()
    assert {name:sha256_file(old/name) for name in FILES}==before
    print("PASS isolated migration: all records mapped, no raw mutation, pending identity, persistent gate after re-registration/import, no overwrite/sidecar rejection")

def main():
    with tempfile.TemporaryDirectory() as d:
        tmp=Path(d)
        date_guard_tests(tmp)
        migration_tests(tmp)
    print("PASS test_db_migration_r4 (synthetic only)")

if __name__=="__main__":
    main()
