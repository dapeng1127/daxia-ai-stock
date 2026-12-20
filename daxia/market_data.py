from __future__ import annotations
import sqlite3, json
from pathlib import Path
import pandas as pd
import numpy as np

REQUIRED=["date","symbol","market","open","high","low","close","volume"]
OPTIONAL=["turnover","currency","adjustment","source"]

def connect(db_path):
    p=Path(db_path); p.parent.mkdir(parents=True,exist_ok=True)
    con=sqlite3.connect(p)
    con.execute("""CREATE TABLE IF NOT EXISTS daily_bars(
      market TEXT NOT NULL, symbol TEXT NOT NULL, date TEXT NOT NULL,
      open REAL, high REAL, low REAL, close REAL, volume REAL,
      turnover REAL, currency TEXT, adjustment TEXT, source TEXT,
      PRIMARY KEY(market,symbol,date))""")
    con.execute("""CREATE TABLE IF NOT EXISTS import_log(
      id INTEGER PRIMARY KEY AUTOINCREMENT, imported_at TEXT DEFAULT CURRENT_TIMESTAMP,
      filename TEXT, rows_received INTEGER, rows_inserted INTEGER,
      rows_replaced INTEGER, rows_rejected INTEGER, note TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS symbol_master(
      market TEXT NOT NULL, symbol TEXT NOT NULL, company_name TEXT,
      exchange TEXT, currency TEXT, active INTEGER DEFAULT 1,
      PRIMARY KEY(market,symbol))""")
    con.commit()
    return con

def normalize_frame(raw):
    x=raw.copy()
    x.columns=[str(c).strip().lower() for c in x.columns]
    missing=[c for c in REQUIRED if c not in x.columns]
    if missing: raise ValueError(f"缺少必需字段: {missing}")
    for c in OPTIONAL:
        if c not in x.columns: x[c]=None
    x["date"]=pd.to_datetime(x["date"],errors="coerce").dt.strftime("%Y-%m-%d")
    x["symbol"]=x["symbol"].astype(str).str.strip().str.upper()
    x["market"]=x["market"].astype(str).str.strip().str.upper()
    for c in ["open","high","low","close","volume","turnover"]:
        x[c]=pd.to_numeric(x[c],errors="coerce")
    x["currency"]=x["currency"].where(x["currency"].notna(),x["market"].map({"US":"USD","HK":"HKD","CN":"CNY"}))
    # OHLC consistency checks
    valid=x[REQUIRED].notna().all(axis=1)
    valid &= x[["open","high","low","close"]].gt(0).all(axis=1)
    valid &= x["volume"].ge(0)
    valid &= x["high"].ge(x[["open","low","close"]].max(axis=1))
    valid &= x["low"].le(x[["open","high","close"]].min(axis=1))
    valid &= x["market"].isin(["US","HK","CN"])
    rejected=x.loc[~valid].copy()
    x=x.loc[valid].copy()
    x=x.sort_values(["market","symbol","date"]).drop_duplicates(["market","symbol","date"],keep="last")
    return x,rejected

def import_csv(csv_path,db_path):
    raw=pd.read_csv(csv_path,encoding="utf-8-sig")
    clean,rejected=normalize_frame(raw)
    con=connect(db_path)
    inserted=0; replaced=0
    for _,r in clean.iterrows():
        key=(r.market,r.symbol,r.date)
        old=con.execute("SELECT 1 FROM daily_bars WHERE market=? AND symbol=? AND date=?",key).fetchone()
        vals=tuple(None if pd.isna(r[c]) else r[c] for c in [
          "market","symbol","date","open","high","low","close","volume","turnover","currency","adjustment","source"])
        con.execute("""INSERT INTO daily_bars
          (market,symbol,date,open,high,low,close,volume,turnover,currency,adjustment,source)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
          ON CONFLICT(market,symbol,date) DO UPDATE SET
          open=excluded.open,high=excluded.high,low=excluded.low,close=excluded.close,
          volume=excluded.volume,turnover=excluded.turnover,currency=excluded.currency,
          adjustment=excluded.adjustment,source=excluded.source""",vals)
        if old: replaced+=1
        else: inserted+=1
        con.execute("""INSERT INTO symbol_master(market,symbol,currency)
          VALUES(?,?,?) ON CONFLICT(market,symbol) DO UPDATE SET currency=excluded.currency""",
          (r.market,r.symbol,r.currency))
    con.execute("""INSERT INTO import_log(filename,rows_received,rows_inserted,rows_replaced,rows_rejected,note)
      VALUES(?,?,?,?,?,?)""",(Path(csv_path).name,len(raw),inserted,replaced,len(rejected),"CSV导入"))
    con.commit(); con.close()
    return {"received":len(raw),"inserted":inserted,"replaced":replaced,"rejected":len(rejected)},rejected

def load_daily(db_path,market=None,symbol=None):
    con=connect(db_path)
    q="SELECT * FROM daily_bars WHERE 1=1"; args=[]
    if market: q+=" AND market=?"; args.append(market.upper())
    if symbol: q+=" AND symbol=?"; args.append(symbol.upper())
    q+=" ORDER BY market,symbol,date"
    x=pd.read_sql_query(q,con,params=args); con.close()
    if not x.empty: x["date"]=pd.to_datetime(x.date)
    return x

def resample_ohlcv(daily,rule):
    if daily.empty: return daily.copy()
    z=daily.set_index("date")
    agg={"open":"first","high":"max","low":"min","close":"last","volume":"sum"}
    if "turnover" in z.columns: agg["turnover"]="sum"
    out=z.resample(rule,label="right",closed="right").agg(agg).dropna(subset=["close"]).reset_index()
    return out

def build_periodic_bars(daily):
    if daily.empty: return pd.DataFrame(),pd.DataFrame()
    w=resample_ohlcv(daily,"W-FRI"); q=resample_ohlcv(daily,"QE")
    return w,q

def coverage_report(db_path):
    x=load_daily(db_path)
    if x.empty: return pd.DataFrame(columns=["market","symbol","bars","first_date","last_date","last_close","currency"])
    return x.groupby(["market","symbol"]).agg(
      bars=("date","size"),first_date=("date","min"),last_date=("date","max"),
      last_close=("close","last"),currency=("currency","last")
    ).reset_index()

def export_market(db_path,outdir="output"):
    out=Path(outdir); out.mkdir(parents=True,exist_ok=True)
    x=load_daily(db_path)
    x.to_csv(out/"normalized_daily_bars.csv",index=False,encoding="utf-8-sig")
    coverage_report(db_path).to_csv(out/"coverage_report.csv",index=False,encoding="utf-8-sig")
    periodic=[]
    for (m,s),g in x.groupby(["market","symbol"]):
        w,q=build_periodic_bars(g)
        for tf,frame in [("W",w),("Q",q)]:
            if not frame.empty:
                frame.insert(0,"timeframe",tf); frame.insert(0,"symbol",s); frame.insert(0,"market",m)
                periodic.append(frame)
    pd.concat(periodic,ignore_index=True).to_csv(out/"weekly_quarterly_bars.csv",index=False,encoding="utf-8-sig") if periodic else None
    return x,coverage_report(db_path)
