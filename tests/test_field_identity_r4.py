"""Synthetic QA only: old/new entry paths using real temp SQLite, never real quote data."""
import sys, os, sqlite3, json, tempfile, ast
from pathlib import Path
from unittest.mock import patch
from io import BytesIO
import pandas as pd
base=Path(__file__).resolve().parents[1]; mode="new";sys.path.insert(0,str(base))
from daxia import market_data as M, market_fetch as F, observer as O, alerts as A
from daxia import scanner
checks=0
def ck(condition,label):
    global checks
    checks+=1
    assert condition,label
def rows(con,table):return con.execute(f"SELECT * FROM {table} ORDER BY 1,2,3").fetchall()
def bar(symbol,market,day,price):
    return dict(date=day,symbol=symbol,market=market,open=price,high=price+1,low=price-1,close=price,volume=10000,turnover=100000,currency={"CN":"CNY","US":"USD"}[market],adjustment="fixture",source="SYNTHETIC TEST ONLY")
def as_candidate(m,s,date="2026-06-30"):
    return dict(market=m,symbol=s,asof=date,score=90,weekly_buy_pass=True,liquidity_pass=True,alert_status="TECHNICAL_SIGNAL",signal_type="FIXTURE",last_close=20,currency="CNY" if m=="CN" else "USD")
def insert_legacy(c,r):
    c.execute("INSERT INTO daily_bars(market,symbol,date,open,high,low,close,volume,turnover,currency,adjustment,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",tuple(r[k] for k in ("market","symbol","date","open","high","low","close","volume","turnover","currency","adjustment","source")))
def seed(db):
    con=M.connect(db);days=pd.bdate_range("2025-10-01",periods=160).strftime("%Y-%m-%d")
    for s,market,price,name in [
        ("59","CN",19,"UNVERIFIED SHORT FIXTURE"),("000059","CN",29,"FIXTURE EXACT 000059"),
        ("9","CN",12,"UNVERIFIED SHORT FIXTURE"),("000009","CN",12,"FIXTURE EXACT 000009"),
        ("000011","CN",17,"FIXTURE EXACT 000011"),("11","CN",17,"UNVERIFIED SHORT FIXTURE"),
        ("31","CN",31,"UNVERIFIED SHORT FIXTURE"),("000031","CN",31,None),
        ("BRK.B","US",100,"FIXTURE DOT CLASS"),("BRK-B","US",101,"FIXTURE HYPHEN CLASS")]:
        con.execute("INSERT INTO symbol_master(market,symbol,company_name,currency,active) VALUES(?,?,?,?,1)",(market,s,name,"CNY" if market=="CN" else "USD"))
        for i,day in enumerate(days):insert_legacy(con,bar(s,market,day,price+i*0.01))
    con.commit();snap=rows(con,"daily_bars");con.close();return snap,days[-1]
def cfg_for(tmp):
    cfg=json.loads((base/"config.json").read_text())
    cfg["observation_pool"]["track_rejected"]=True
    cfg["alerts"]["email"]["enabled"]=False
    cfg["alerts"]["database"]=str(tmp/"alerts.db")
    cfg["fundamentals"]["file"]=str(tmp/"missing.csv")
    return cfg
def test_field_identity_r4():
    with tempfile.TemporaryDirectory() as td:
        tmp=Path(td);db=tmp/"market.db";pooldb=tmp/"pool.db";original,last=seed(db);cfg=cfg_for(tmp)
        # Actual scanner and updater eligibility, not reimplemented algorithms.
        scan=scanner.scan_market(str(db),cfg,market_filter="CN")
        print("SCAN_SYMBOLS",scan.symbol.tolist())
        update_symbols=[s for m,s,c in F._symbols(str(db)) if m=="CN"]
        print("UPDATE_SYMBOLS",update_symbols)
        if mode=="old":
            ck(set(scan.symbol)=={"59","000059","9","000009","11","000011","31","000031"},"baseline scanner duplicates")
            ck("59" in update_symbols and "000059" in update_symbols,"baseline updater duplicates")
        else:
            ck(set(scan.symbol)=={"000009","000011","000031"},"scan gate")
            ck(set(update_symbols)=={"000009","000011","000031"},"update gate")
            ck(len(M.load_daily(db,include_quarantined=True))==1600,"raw all bars preserved")
            ck(len(M.load_daily(db))==800,"current eligible 5x160")
            health=F.market_data_health(str(db),"CN")
            ck(health["listed_symbols"]==3 and health["identity_excluded_symbols"]==5,"health distinguishes quarantine")
            c=M.connect(db);ck(rows(c,"daily_bars")==original,"scan/health did not write raw bars");c.close()
        # Old CSV import can accept short or letter aliases; after patch reject entire exact security when collision.
        fresh=tmp/"fresh.db";csv=tmp/"input.csv"
        pd.DataFrame([bar("59","CN",last,22),bar("000059","CN",last,31),bar("000059","CN","2026-07-01",31),
                      bar("TEST","CN",last,17),bar("000011","CN",last,17),bar("１２３４５６","CN",last,11),
                      bar("BRK.B","US",last,100),bar("BRK-B","US",last,100)]).to_csv(csv,index=False,encoding="utf-8-sig")
        stats,rejected=M.import_csv(csv,str(fresh));print("CSV_IMPORT",stats, list(rejected.get("reject_reason",[])))
        if mode=="old":
            ck(stats["inserted"]==8,"old accepts short/letters")
        else:
            ck(stats["inserted"]==3 and stats["rejected"]==5,"strict and same-file whole security collision")
            ck(set(M.load_daily(str(fresh)).symbol)=={"000011","BRK.B","BRK-B"},"exact US identifiers")
            # Existing conflict and incoming divergent exact code are wholly rejected; earlier unrelated day not written.
            pd.DataFrame([bar("000059","CN",last,300),bar("000009","CN",last,999),bar("000009","CN","2026-07-01",99),bar("9","CN",last,999)]).to_csv(csv,index=False,encoding="utf-8-sig")
            stats,rejected=M.import_csv(csv,str(db))
            ck(stats["inserted"]==stats["replaced"]==0 and stats["rejected"]==4,"historical collisions atomic by security")
            c=M.connect(db);ck(rows(c,"daily_bars")==original,"blocked original SQLite bytes by rows unchanged");c.close()
            # Normal exact current identities are unaffected including an exact price match to historic short code.
            p=12+159*0.01
            pd.DataFrame([bar("000009","CN",last,p),bar("BRK.B","US",last,200),bar("BRK-B","US",last,201)]).to_csv(csv,index=False,encoding="utf-8-sig")
            stats,rejected=M.import_csv(csv,str(db));ck(stats["replaced"]==3 and stats["rejected"]==0,"valid exact code updates distinct US forms")
        # Create observation pool from actual candidate persistence and test date collision.
        valid=pd.DataFrame([as_candidate("CN","000011")])
        O.update_pool(valid,pooldb,cfg);A.persist_new_events(valid,cfg["alerts"]["database"])
        actual=O.get_pool(pooldb).iloc[0]["last_seen"]
        ac=sqlite3.connect(cfg["alerts"]["database"]);event=ac.execute("SELECT signal_date FROM signal_events").fetchone()[0];ac.close()
        print("OBSERVED_DATE",repr(actual)[:120],"SIGNAL_DATE",repr(event)[:120])
        if mode=="old":
            ck("<bound method" in actual and "<bound method" in event,"reproduce both corrupt dates")
        else:
            ck(actual==event=="2026-06-30","correct dates")
            O.update_pool(valid,pooldb,cfg);ck(len(O.get_pool(pooldb))==1,"repeat scan idempotent")
            ck(not A.persist_new_events(valid,cfg["alerts"]["database"]),"event idempotent")
            # Historical old raw records retained, isolated from active export.
            pc=O.connect(pooldb)
            for code,d in [("59","<bound method NDFrame.asof>"),("000059","2026-06-30"),("9","2026-06-30"),("000009","<bound method NDFrame.asof>"),("000031","2026-06-30"),("BRK.B","2026-06-30"),("BRK-B","2026-06-30")]:
                pc.execute("INSERT INTO stock_tracking(market,symbol,first_seen,last_seen,current_status,score,last_close) VALUES(?,?,?,?,?,?,?)",("US" if code.startswith("BRK") else "CN",code,d,d,"TECHNICAL_SIGNAL",99,20))
                pc.execute("INSERT INTO status_history(market,symbol,asof,new_status,score) VALUES(?,?,?,?,?)",("US" if code.startswith("BRK") else "CN",code,d,"TECHNICAL_SIGNAL",99))
            pc.commit();raw_pool=rows(pc,"stock_tracking");raw_history=rows(pc,"status_history");pc.close()
            current,quarantine=O.observation_view(O.get_pool(pooldb),db)
            print("CURRENT_POOL",current[["symbol","company_name","name_source","last_seen"]].to_dict("records"))
            print("QUARANTINE",quarantine[["symbol","quality_reason"]].to_dict("records"))
            ck(set(current.symbol)=={"000011","000031","BRK.B","BRK-B"},"no quarantined active TECHNICAL_SIGNAL")
            ck(set(quarantine.symbol)=={"59","000059","9","000009"},"short/conflict and bad date separately quarantined")
            ck(current.set_index("symbol").loc["000011","company_name"]=="FIXTURE EXACT 000011","exact-name join")
            ck(current.set_index("symbol").loc["000031","company_name"]=="未登记名称","unknown explicitly no fabrication")
            ck(current.set_index("symbol").loc["000011","name_source"]=="历史目录（来源未记录）","legacy source unknown")
            exported,history=O.export_pool(pooldb,tmp/"exports",market_db_path=db)
            ck(set(exported.symbol)==set(current.symbol),"active export excludes all quarantine")
            ck("59" not in set(history.symbol) and "000059" not in set(history.symbol),"history valid export identity gate")
            pc=O.connect(pooldb);ck(rows(pc,"stock_tracking")==raw_pool and rows(pc,"status_history")==raw_history,"existing raw records never modified by view/export");pc.close()
            ck((tmp/"exports"/"identity_quarantine_ARCHIVE_ONLY.csv").exists() and len(pd.read_csv(tmp/"exports"/"observation_pool_RAW_ARCHIVE_ONLY.csv",dtype=str))==8,"raw archive preserved")
            O.update_pool(pd.DataFrame([as_candidate("CN","000009")]),pooldb,cfg)
            after,quarantine2=O.observation_view(O.get_pool(pooldb),db)
            ck("000009" in set(after.symbol) and "9" in set(quarantine2.symbol),"new valid scan refreshes canonical state; short not merged")
            # Malformed source cannot pollute the observer or alert database.
            for fn,args in [(O.update_pool,(pd.DataFrame([as_candidate("CN","59")]),pooldb,cfg)),(A.persist_new_events,(pd.DataFrame([as_candidate("CN","59")]),cfg["alerts"]["database"]))]:
                try:fn(*args)
                except ValueError:pass
                else:raise AssertionError("invalid short accepted")
            # Real updater entry with mock provider; filter before all network request attempts.
            sent=[]
            def fake(symbol,start):
                sent.append(symbol)
                return pd.DataFrame([bar(symbol,"CN","2026-07-02",20)])
            with patch.object(F,"_fetch_cn",side_effect=fake):
                res=F.update_existing_symbols(str(db),market_filter="CN",pause_seconds=0)
            ck(set(sent)=={"000009","000011","000031"} and res["updated_symbols"]==3,"real updater callback excludes conflict")
        # Actual listing parse and upsert with two mock official-directory formats, overlap and old record.
        listingdb=tmp/"listing.db";con=M.connect(listingdb);con.execute("INSERT INTO symbol_master(market,symbol,company_name,currency,active) VALUES('US','OLD','Historical fixture','USD',1)");con.commit();con.close()
        raw1=b"Nasdaq Traded|Symbol|Security Name|ETF|Test Issue\nY|AAPL|Fixture Apple - Common Stock|N|N\nY|MSFT|Fixture Microsoft - Common Stock|N|N\n"
        raw2=b"ACT Symbol|Security Name|ETF|Test Issue\nAAPL|Fixture Apple - Common Stock|N|N\nBRK.B|Fixture Class - Common Stock|N|N\n"
        with patch("urllib.request.urlopen",side_effect=[BytesIO(raw1),BytesIO(raw2)]):
            discovery=F.discover_and_register_symbols(str(listingdb),"US")
        print("DISCOVERY",discovery)
        if mode=="old":ck(discovery["discovered"]==4 and discovery["registered_total"]==4,"old conflates duplicate and historical counts")
        else:
            ck(discovery["discovered"]==4 and discovery["returned_unique"]==3 and discovery["registered_total"]==4 and discovery["not_returned_this_time"]==1,"counts exact")
            c=M.connect(listingdb)
            ck(c.execute("SELECT active FROM symbol_master WHERE market='US' AND symbol='OLD'").fetchone()==(1,),"no retirement or deletion without approval")
            ck(c.execute("SELECT company_name,name_source FROM symbol_master WHERE market='US' AND symbol='AAPL'").fetchone()==("Fixture Apple - Common Stock","Nasdaq Trader symbol directories"),"new exact directory provenance")
            c.close()
        # Production desktop modal strings: literal backslash-newline bug.
        src=(base/"daxia/desktop.py").read_text()
        bad=[n.value for n in ast.walk(ast.parse(src)) if isinstance(n,ast.Constant) and isinstance(n.value,str) and "\\n" in n.value]
        print("LITERAL_BACKSLASH_POPUP_FRAGMENTS",len(bad))
        if mode=="old":ck(len(bad)>0,"old escaped literals")
        else:ck(not bad and '"company_name": "股票名称"' in src,"desktop real newline and name column")
    print("PASS",mode,checks)

if __name__=="__main__":
    test_field_identity_r4()
