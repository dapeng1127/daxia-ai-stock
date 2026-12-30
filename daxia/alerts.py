from __future__ import annotations
import os, sqlite3, json, smtplib
from email.message import EmailMessage
from pathlib import Path
import pandas as pd
from daxia.symbol_identity import valid_cn_code, valid_asof

def connect_alerts(path):
    p=Path(path); p.parent.mkdir(parents=True,exist_ok=True)
    con=sqlite3.connect(p)
    con.execute("""CREATE TABLE IF NOT EXISTS signal_events(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      market TEXT NOT NULL,symbol TEXT NOT NULL,signal_date TEXT NOT NULL,
      signal_type TEXT NOT NULL,score INTEGER NOT NULL,status TEXT NOT NULL,
      details TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP,
      UNIQUE(market,symbol,signal_date,signal_type))""")
    con.execute("""CREATE TABLE IF NOT EXISTS notification_log(
      id INTEGER PRIMARY KEY AUTOINCREMENT,event_id INTEGER,channel TEXT,
      status TEXT,detail TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    con.commit()
    return con

def score_row(row,cfg):
    w=cfg["alerts"]["score_weights"]
    parts={
      "fundamental":bool(row.get("fundamental_pass",False)),
      "liquidity":bool(row.get("liquidity_pass",False)),
      "quarterly":bool(row.get("quarterly_proxy_pass",False)),
      "weekly_setup":bool(row.get("weekly_dual_setup",False)),
      "weekly_buy":bool(row.get("weekly_buy_pass",False))
    }
    score=sum(w.get(k,0) for k,v in parts.items() if v)
    # Beta fast edition is technical-only: label a chart condition as a
    # technical signal, not a fundamentals-confirmed buy recommendation.
    if parts["weekly_buy"] and parts["liquidity"]:
        status="TECHNICAL_SIGNAL"
    elif score>=cfg["alerts"]["watch_threshold_score"]:
        status="WATCH"
    else:
        status="REJECT"
    return score,status,parts

def build_alert_candidates(scan_results,cfg):
    if scan_results.empty: return pd.DataFrame()
    rows=[]
    for _,r in scan_results.iterrows():
        score,status,parts=score_row(r,cfg)
        rows.append({**r.to_dict(),"score":score,"alert_status":status,
                     "signal_type":"WEEKLY_DUAL_SKDJ_GC" if parts["weekly_buy"] else "WATCHLIST",
                     "score_parts":json.dumps(parts,ensure_ascii=False)})
    return pd.DataFrame(rows).sort_values(["score","market","symbol"],ascending=[False,True,True])

def persist_new_events(candidates,db_path):
    new_ids=[]
    if candidates.empty:
        return new_ids
    eligible = candidates[candidates.alert_status.isin(["WATCH","TECHNICAL_SIGNAL"])]
    for _, r in eligible.iterrows():
        if valid_asof(r.get("asof")) is None:
            raise ValueError("信号缺少有效asof日期")
        if str(r["market"]).upper() == "CN" and not valid_cn_code(str(r["symbol"])):
            raise ValueError("A股信号代码非6位，拒绝写入")
    con=connect_alerts(db_path)
    for _,r in eligible.iterrows():
        cur=con.execute("""INSERT OR IGNORE INTO signal_events
          (market,symbol,signal_date,signal_type,score,status,details)
          VALUES(?,?,?,?,?,?,?)""",
          (str(r.market),str(r.symbol),valid_asof(r["asof"]),str(r.signal_type),int(r.score),
           str(r.alert_status),r.to_json(force_ascii=False)))
        if cur.rowcount:
            new_ids.append(cur.lastrowid)
    con.commit(); con.close()
    return new_ids

def get_new_events(db_path,event_ids):
    if not event_ids: return pd.DataFrame()
    con=connect_alerts(db_path)
    marks=",".join(["?"]*len(event_ids))
    x=pd.read_sql_query(f"SELECT * FROM signal_events WHERE id IN ({marks}) ORDER BY id",con,params=event_ids)
    con.close()
    return x

def send_email(events,email_cfg):
    if not email_cfg.get("enabled"): return {"status":"disabled","detail":"邮件通知未启用"}
    password=os.getenv(email_cfg.get("password_env","DAXIA_SMTP_PASSWORD"))
    required=["smtp_host","smtp_port","username","sender","recipient"]
    missing=[k for k in required if not email_cfg.get(k)]
    if missing or not password:
        return {"status":"failed","detail":f"邮件配置缺失: {missing + ([] if password else ['环境变量密码'])}"}
    if events.empty: return {"status":"skipped","detail":"没有新事件"}
    msg=EmailMessage()
    msg["Subject"]=f"大侠AI股票信号提醒：{len(events)}条新事件"
    msg["From"]=email_cfg["sender"]; msg["To"]=email_cfg["recipient"]
    lines=["大侠AI全球选股系统信号提醒","以下为程序筛选结果，仅供研究观察，不构成买卖指令。",""]
    for _,r in events.iterrows():
        lines.append(f"{r['market']} {r['symbol']} | {r['status']} | score={r['score']} | date={r['signal_date']}")
    msg.set_content("\n".join(lines))
    try:
        with smtplib.SMTP(email_cfg["smtp_host"],int(email_cfg["smtp_port"]),timeout=20) as server:
            if email_cfg.get("use_starttls",True): server.starttls()
            server.login(email_cfg["username"],password)
            server.send_message(msg)
        return {"status":"sent","detail":f"发送{len(events)}条提醒"}
    except Exception as e:
        return {"status":"failed","detail":str(e)}

def log_notification(db_path,event_ids,channel,result):
    con=connect_alerts(db_path)
    for eid in event_ids:
        con.execute("INSERT INTO notification_log(event_id,channel,status,detail) VALUES(?,?,?,?)",
          (eid,channel,result.get("status","unknown"),result.get("detail","")))
    con.commit(); con.close()

def run_alerts(scan_results,cfg):
    candidates=build_alert_candidates(scan_results,cfg)
    alert_db=cfg["alerts"]["database"]
    ids=persist_new_events(candidates,alert_db)
    events=get_new_events(alert_db,ids)
    email_result=send_email(events,cfg["alerts"]["email"])
    if ids: log_notification(alert_db,ids,"email",email_result)
    return candidates,events,email_result
