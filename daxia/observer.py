from __future__ import annotations
import sqlite3, json
from pathlib import Path
import pandas as pd

SCHEMA="""
CREATE TABLE IF NOT EXISTS stock_tracking(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 market TEXT NOT NULL, symbol TEXT NOT NULL,
 first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
 current_status TEXT NOT NULL, score INTEGER NOT NULL,
 fundamental_pass INTEGER, liquidity_pass INTEGER, quarterly_pass INTEGER,
 weekly_setup INTEGER, weekly_buy INTEGER,
 last_close REAL, currency TEXT, reason TEXT,
 UNIQUE(market,symbol)
);
CREATE TABLE IF NOT EXISTS status_history(
 id INTEGER PRIMARY KEY AUTOINCREMENT, market TEXT NOT NULL, symbol TEXT NOT NULL,
 asof TEXT NOT NULL, old_status TEXT, new_status TEXT NOT NULL,
 score INTEGER NOT NULL, details TEXT,
 UNIQUE(market,symbol,asof,new_status)
);
"""

def connect(path):
    p=Path(path); p.parent.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(p); c.executescript(SCHEMA); c.commit(); return c

def classify(row,cfg):
    score=int(row.get("score",0))
    if bool(row.get("weekly_buy_pass",False)) and bool(row.get("fundamental_pass",False)) and bool(row.get("liquidity_pass",False)):
        return "BUY_SIGNAL"
    if score>=cfg["observation_pool"]["near_buy_score"]:
        return "NEAR_BUY"
    if score>=cfg["observation_pool"]["watch_score"]:
        return "WATCH"
    return "REJECT"

def update_pool(candidates,path,cfg):
    c=connect(path); changes=[]
    if candidates is None or candidates.empty:
        c.close(); return pd.DataFrame()
    for _,r in candidates.iterrows():
        market=str(r.market).upper(); symbol=str(r.symbol).upper()
        date=str(r.asof); status=classify(r,cfg); score=int(r.get("score",0))
        if status=="REJECT" and not cfg["observation_pool"].get("track_rejected",False):
            continue
        old=c.execute("SELECT current_status FROM stock_tracking WHERE market=? AND symbol=?",(market,symbol)).fetchone()
        old_status=old[0] if old else None
        details=r.to_json(force_ascii=False)
        c.execute("""INSERT INTO stock_tracking
          (market,symbol,first_seen,last_seen,current_status,score,fundamental_pass,
           liquidity_pass,quarterly_pass,weekly_setup,weekly_buy,last_close,currency,reason)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
          ON CONFLICT(market,symbol) DO UPDATE SET
          last_seen=excluded.last_seen,current_status=excluded.current_status,score=excluded.score,
          fundamental_pass=excluded.fundamental_pass,liquidity_pass=excluded.liquidity_pass,
          quarterly_pass=excluded.quarterly_pass,weekly_setup=excluded.weekly_setup,
          weekly_buy=excluded.weekly_buy,last_close=excluded.last_close,currency=excluded.currency,
          reason=excluded.reason""",
          (market,symbol,date,date,status,score,
           int(bool(r.get("fundamental_pass",False))),int(bool(r.get("liquidity_pass",False))),
           int(bool(r.get("quarterly_proxy_pass",False))),int(bool(r.get("weekly_dual_setup",False))),
           int(bool(r.get("weekly_buy_pass",False))),
           float(r.last_close) if pd.notna(r.get("last_close",float("nan"))) else (
             float(r.close) if pd.notna(r.get("close",float("nan"))) else None),
           None if pd.isna(r.get("currency")) else str(r.get("currency")),
           str(r.get("failed_checks",""))))
        if old_status!=status:
            c.execute("""INSERT OR IGNORE INTO status_history
              (market,symbol,asof,old_status,new_status,score,details)
              VALUES(?,?,?,?,?,?,?)""",(market,symbol,date,old_status,status,score,details))
            changes.append({"market":market,"symbol":symbol,"date":date,
              "old_status":old_status,"new_status":status,"score":score})
    c.commit(); c.close()
    return pd.DataFrame(changes)

def get_pool(path,status=None):
    c=connect(path)
    q="SELECT * FROM stock_tracking"; args=[]
    if status:
        q+=" WHERE current_status=?"; args.append(status)
    q+=" ORDER BY score DESC,market,symbol"
    x=pd.read_sql_query(q,c,params=args); c.close(); return x

def get_history(path,market=None,symbol=None):
    c=connect(path); q="SELECT * FROM status_history WHERE 1=1"; args=[]
    if market: q+=" AND market=?"; args.append(market.upper())
    if symbol: q+=" AND symbol=?"; args.append(symbol.upper())
    q+=" ORDER BY asof DESC,id DESC"
    x=pd.read_sql_query(q,c,params=args); c.close(); return x

def export_pool(path,outdir):
    out=Path(outdir); out.mkdir(parents=True,exist_ok=True)
    pool=get_pool(path); history=get_history(path)
    pool.to_csv(out/"observation_pool.csv",index=False,encoding="utf-8-sig")
    history.to_csv(out/"observation_history.csv",index=False,encoding="utf-8-sig")
    return pool,history
