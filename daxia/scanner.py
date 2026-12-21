from __future__ import annotations
import re
import json
from pathlib import Path
import numpy as np
import pandas as pd
from daxia.market_data import load_daily, resample_ohlcv

def load_config(path="config.json"):
    return json.loads(Path(path).read_text(encoding="utf-8"))

def sma_tdx(s,n,m=1):
    a=pd.to_numeric(s,errors="coerce").to_numpy(float)
    out=np.full(len(a),np.nan); prev=np.nan
    for i,v in enumerate(a):
        if not np.isfinite(v): continue
        prev=v if not np.isfinite(prev) else (m*v+(n-m)*prev)/n
        out[i]=prev
    return pd.Series(out,index=s.index)

def cross_up(a,b):
    return (a>b)&(a.shift(1)<=b.shift(1))

def add_weekly_indicators(w,cfg):
    x=w.copy().sort_values("date").reset_index(drop=True)
    s=cfg["technical"]["skdj"]; l=cfg["technical"]["lwr"]
    hh=x.high.rolling(s["n"],min_periods=s["n"]).max()
    ll=x.low.rolling(s["n"],min_periods=s["n"]).min()
    r=(x.close-ll)/(hh-ll).replace(0,np.nan)*100
    x["sk"]=sma_tdx(r,s["m1"]); x["dk"]=sma_tdx(x.sk,s["m2"])
    x["golden_cross"]=cross_up(x.sk,x.dk)
    hh=x.high.rolling(l["n"],min_periods=l["n"]).max()
    ll=x.low.rolling(l["n"],min_periods=l["n"]).min()
    wr=(hh-x.close)/(hh-ll).replace(0,np.nan)*100
    x["lwr1"]=sma_tdx(wr,l["m1"]); x["lwr2"]=sma_tdx(x.lwr1,l["m2"])
    x["lwr_normalized"]=100-x.lwr2
    x["dual_distance"]=(x.sk-x.lwr_normalized).abs()
    x["dual_setup"]=(x.sk<s["oversold"])&(x.lwr2>l["high_zone"])&(
       x.dual_distance<=cfg["technical"]["dual_line"]["max_normalized_distance"])
    x["weekly_buy"]=x.dual_setup & x.golden_cross
    return x

def latest_completed_weekly(weekly, asof):
    """Return only W-FRI bars whose Friday label is on/before the scan date.

    A still-forming current-week candle must not trigger a signal because its
    high/low/close can change before the week ends (repainting/look-ahead risk).
    """
    if weekly is None or weekly.empty:
        return weekly.copy() if weekly is not None else pd.DataFrame()
    x=weekly.copy()
    x["date"]=pd.to_datetime(x["date"])
    return x[x.date<=pd.Timestamp(asof)].reset_index(drop=True)


def quarterly_proxy(daily,cfg):
    q=resample_ohlcv(daily,"QE").reset_index(drop=True)
    p=cfg["technical"]["quarterly"]
    a=q.high.to_numpy(float); piv=[]
    for i in range(p["pivot_left"],len(q)-p["pivot_right"]):
        win=a[i-p["pivot_left"]:i+p["pivot_right"]+1]
        if np.isfinite(a[i]) and a[i]==np.nanmax(win) and np.sum(win==a[i])==1:
            piv.append(i)
    signals=[]
    for qi,row in q.iterrows():
        known=[i for i in piv if i+p["pivot_right"]<=qi and i<qi]
        if not known: continue
        pi=known[-1]; peak=q.iloc[pi]
        prior=[i for i in known if i<pi][-p["prior_pivots"]:]
        left_low=(not prior) or float(peak.high)<=min(float(q.iloc[i].high) for i in prior)
        higher=float(row.volume)>float(peak.volume)
        contraction=float(row.close)>float(peak.high) and float(row.volume)<float(peak.volume)
        if left_low and (higher or contraction):
            next_day=daily.loc[daily.date>row.date,"date"]
            if len(next_day): signals.append(pd.Timestamp(next_day.iloc[0]))
    return set(signals)

def latest_fundamental(fundamentals,market,symbol,asof,cfg):
    if fundamentals is None or fundamentals.empty:
        return {"fundamental_pass":False,"fundamental_reason":"缺少基本面数据"}
    f=fundamentals[(fundamentals.market.astype(str).str.upper()==market.upper()) &
                   (fundamentals.symbol.astype(str).str.upper()==symbol.upper())].copy()
    if f.empty: return {"fundamental_pass":False,"fundamental_reason":"未找到该股票基本面记录"}
    f["filing_date"]=pd.to_datetime(f.filing_date,errors="coerce")
    f=f[f.filing_date<=pd.Timestamp(asof)].sort_values(["report_period","filing_date"])
    if f.empty: return {"fundamental_pass":False,"fundamental_reason":"截至扫描日没有已披露财报"}
    f=f.drop_duplicates("report_period",keep="last")
    cur=f.iloc[-1]
    # Compare with the same fiscal quarter one year earlier, not the immediately
    # preceding quarter. Comparing Q2 with Q1 would mislabel QoQ as YoY.
    period_match = re.fullmatch(r"(\d{4})Q([1-4])", str(cur.report_period).upper())
    if not period_match:
        return {"fundamental_pass":False,"fundamental_reason":"报告期格式无法识别，需使用YYYYQn格式"}
    prior_period = f"{int(period_match.group(1))-1}Q{period_match.group(2)}"
    prior = f[f.report_period.astype(str).str.upper() == prior_period]
    if prior.empty:
        return {"fundamental_pass":False,"fundamental_reason":f"缺少去年同期报告 {prior_period}，无法计算同比"}
    prev=prior.iloc[-1]
    def growth(a,b):
        try:
            if pd.isna(a) or pd.isna(b) or float(b)==0: return np.nan
            return float(a)/float(b)-1
        except Exception: return np.nan
    rev_yoy=growth(cur.revenue,prev.revenue)
    ni_yoy=growth(cur.net_income,prev.net_income)
    op_positive=(pd.notna(cur.operating_income) and float(cur.operating_income)>0)
    ocf_positive=(pd.notna(cur.operating_cash_flow) and float(cur.operating_cash_flow)>0)
    p=cfg["fundamentals"]
    checks=[
      pd.notna(rev_yoy) and rev_yoy>=p["minimum_revenue_yoy"],
      pd.notna(ni_yoy) and ni_yoy>=p["minimum_net_income_yoy"],
      (op_positive if p["require_operating_income_positive"] else True),
      (ocf_positive if p["require_operating_cash_flow_positive"] else True)
    ]
    return {"fundamental_pass":bool(all(checks)),
      "revenue_growth":rev_yoy,"net_income_growth":ni_yoy,
      "operating_income_positive":bool(op_positive),
      "operating_cash_flow_positive":bool(ocf_positive),
      "fundamental_reason":"通过" if all(checks) else "未达到配置的基本面门槛",
      "fundamental_report_period":str(cur.report_period),
      "fundamental_filing_date":cur.filing_date.date().isoformat()}

def scan_market(db_path,cfg,fundamentals_path=None,asof=None,watchlist=None,market_filter=None):
    daily=load_daily(db_path)
    if market_filter:
        market_filter=str(market_filter).strip().upper()
        if market_filter not in {"CN","US","HK"}:
            raise ValueError("市场筛选仅支持 CN/US/HK")
        daily=daily[daily.market.astype(str).str.upper()==market_filter]
        profiles=cfg.get("market_profiles", {})
        if market_filter in profiles:
            market_cfg=dict(cfg)
            selected=profiles[market_filter]
            for section in ("fundamentals","liquidity","technical","scan"):
                if section in selected:
                    section_values=dict(cfg.get(section, {}))
                    section_values.update(selected[section])
                    if section=="fundamentals":
                        section_values["file"]=cfg.get("fundamentals", {}).get("file", section_values.get("file"))
                    market_cfg[section]=section_values
            cfg=market_cfg
    if daily.empty: return pd.DataFrame()
    daily["date"]=pd.to_datetime(daily.date)
    asof=pd.Timestamp(asof) if asof else daily.date.max()
    daily=daily[daily.date<=asof]
    # Fundamentals are optional in the fast technical-screening release.
    fundamentals=None
    fp=Path(fundamentals_path or cfg.get("fundamentals", {}).get("file", ""))
    if fp and fp.exists():
        fundamentals=pd.read_csv(fp,encoding="utf-8-sig")
        fundamentals.columns=[str(c).strip().lower() for c in fundamentals.columns]
        for c in ["revenue","operating_income","net_income","operating_cash_flow"]:
            if c in fundamentals: fundamentals[c]=pd.to_numeric(fundamentals[c],errors="coerce")
        if "filing_date" in fundamentals:
            fundamentals["filing_date"]=pd.to_datetime(fundamentals.filing_date,errors="coerce")
    if watchlist:
        pairs={(m.upper(),s.upper()) for m,s in watchlist}
        daily=daily[daily.apply(lambda r:(str(r.market).upper(),str(r.symbol).upper()) in pairs,axis=1)]
    rows=[]
    for (market,symbol),g in daily.groupby(["market","symbol"]):
        g=g.sort_values("date").drop_duplicates("date").reset_index(drop=True)
        if len(g)<100: continue
        last=g.iloc[-1]; turnover_col=g.get("turnover",pd.Series(index=g.index,dtype=float))
        tail=g.tail(cfg["liquidity"]["lookback_days"])
        turnover= pd.to_numeric(tail.get("turnover"),errors="coerce") if "turnover" in tail else pd.Series(dtype=float)
        avg_turnover=float(turnover.mean()) if len(turnover.dropna()) else np.nan
        turnover_quality="provider_reported"
        if "turnover_quality" in tail.columns and tail.turnover_quality.astype(str).str.contains("estimated").any():
            turnover_quality="estimated"
        if pd.isna(avg_turnover) and cfg["liquidity"]["allow_estimated_turnover"]:
            avg_turnover=float((tail.close*tail.volume).mean()); turnover_quality="estimated_close_times_volume"
        min_turn=float(cfg["liquidity"]["minimum_average_turnover"].get(str(market).upper(),0))
        liquidity_pass=bool(pd.notna(avg_turnover) and avg_turnover>=min_turn and
            (cfg["liquidity"]["allow_estimated_turnover"] or turnover_quality=="provider_reported"))
        fund=latest_fundamental(fundamentals,str(market),str(symbol),asof,cfg)
        weekly=resample_ohlcv(g,"W-FRI")
        weekly=latest_completed_weekly(weekly,asof)
        wi=add_weekly_indicators(weekly,cfg)
        if wi.empty:
            continue
        latest_week=wi.iloc[-1]
        weekly_signal=bool(pd.notna(latest_week.weekly_buy) and latest_week.weekly_buy)
        qsignals=quarterly_proxy(g,cfg)
        quarterly_signal=bool(any(d<=asof for d in qsignals) and max(qsignals)<=asof) if qsignals else False
        checks={
          "fundamental_pass":fund["fundamental_pass"],
          "liquidity_pass":liquidity_pass,
          "quarterly_proxy_pass":quarterly_signal,
          "weekly_buy_pass":weekly_signal
        }
        required=[]
        sc=cfg["scan"]
        if sc.get("require_fundamental_pass", False): required.append(checks["fundamental_pass"])
        if sc.get("require_liquidity_pass", False): required.append(checks["liquidity_pass"])
        if sc.get("require_quarterly_proxy", False): required.append(checks["quarterly_proxy_pass"])
        if sc.get("require_weekly_buy_signal", False): required.append(checks["weekly_buy_pass"])
        final_pass=all(required) if required else True
        active_checks = {
          "fundamental_pass": sc.get("require_fundamental_pass", False),
          "liquidity_pass": sc.get("require_liquidity_pass", False),
          "quarterly_proxy_pass": sc.get("require_quarterly_proxy", False),
          "weekly_buy_pass": sc.get("require_weekly_buy_signal", False)
        }
        rows.append({"market":market,"symbol":symbol,"asof":asof.date().isoformat(),
          "close":float(last.close),"currency":last.get("currency",None),
          "average_turnover_20d":avg_turnover,"turnover_quality":turnover_quality,
          "minimum_turnover":min_turn,"liquidity_pass":liquidity_pass,
          **fund,"quarterly_proxy_pass":quarterly_signal,
          "weekly_sk":float(latest_week.sk) if pd.notna(latest_week.sk) else np.nan,
          "weekly_dk":float(latest_week.dk) if pd.notna(latest_week.dk) else np.nan,
          "weekly_lwr2":float(latest_week.lwr2) if pd.notna(latest_week.lwr2) else np.nan,
          "weekly_dual_distance":float(latest_week.dual_distance) if pd.notna(latest_week.dual_distance) else np.nan,
          "weekly_dual_setup":bool(latest_week.dual_setup) if pd.notna(latest_week.dual_setup) else False,
          "weekly_buy_pass":weekly_signal,"final_pass":final_pass,
          "failed_checks":";".join(k for k,v in checks.items() if active_checks.get(k, False) and not v)})
    return pd.DataFrame(rows).sort_values(["final_pass","market","symbol"],ascending=[False,True,True])

def export_scan(results,outdir="output"):
    out=Path(outdir); out.mkdir(parents=True,exist_ok=True)
    results.to_csv(out/"global_scan_results.csv",index=False,encoding="utf-8-sig")
    passed=results[results.final_pass] if not results.empty else results
    passed.to_csv(out/"global_scan_candidates.csv",index=False,encoding="utf-8-sig")
    return out
