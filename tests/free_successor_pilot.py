"""One fixed, necessary corporate-action successor, metadata only; never retries."""
import argparse, datetime as dt, hashlib, inspect, importlib.metadata, math, json, multiprocessing as mp, sys
from pathlib import Path
SYMBOL="sh600150"; START="20250603"; END="20250930"; PIN="1.20.97"; API="stock_zh_a_hist_sina"; DEADLINE=25
SOURCES={
 "selection_merger_report":"https://static.sse.com.cn/stock/disclosure/announcement/c/202505/600150_20250508_RHRN.pdf#page=12",
 "calendar":"https://www.sse.com.cn/disclosure/announcement/general/c/c_20241223_10767108.shtml",
 "halt_resume":"https://static.cninfo.com.cn/finalpage/2025-08-19/1224504273.PDF#page=1",
 "anchor":"https://paper.cnstock.com/html/2025-08/05/content_2101703.htm",
 "dividend":"https://www.sse.com.cn/assortment/stock/list/info/company/index.shtml?COMPANY_CODE=600150",
 "conversion":"https://static.cninfo.com.cn/finalpage/2025-09-04/1224636675.PDF#page=1",
 "new_shares":"https://static.cninfo.com.cn/finalpage/2025-09-12/1224653312.PDF#page=1"}
EVENTS=["2025-06-20","2025-06-23","2025-08-12","2025-08-19","2025-09-04","2025-09-05","2025-09-11","2025-09-16","2025-09-30"]
HALTED={"2025-08-13","2025-08-14","2025-08-15","2025-08-18"}
ANCHOR_DAY="2025-08-04"; ANCHOR=34.04
# In this bounded June 3–September 30 window no scheduled exchange holiday falls on a weekday.
def expected():
    start,end=dt.date(2025,6,3),dt.date(2025,9,30)
    market={(start+dt.timedelta(days=n)).isoformat() for n in range((end-start).days+1) if (start+dt.timedelta(days=n)).weekday()<5}
    return market,market-HALTED
def date_sha(values):
    return hashlib.sha256(("\n".join(sorted(values))+"\n").encode()).hexdigest()
def date_of(v):
    if isinstance(v,dt.datetime):v=v.date()
    if isinstance(v,dt.date):return v.isoformat()
    if not isinstance(v,str):return None
    try:return dt.date.fromisoformat(v).isoformat()
    except ValueError:return None
def number(v):
    try:
        n=float(v)
        return n if not isinstance(v,bool) and math.isfinite(n) else None
    except (TypeError,ValueError,OverflowError):return None
def summary(frame):
    if frame is None or not hasattr(frame,"columns") or not hasattr(frame,"to_dict") or len(frame)==0 or len(frame)>120:
        return {"status":"invalid_or_outside_row_cap","fatal":True}
    cols=list(frame.columns)
    required={"date","open","high","low","close","volume"}
    if len(cols)!=len(set(cols)) or not required.issubset(cols):
        return {"status":"invalid_columns","fatal":True}
    market,need=expected(); returned=[]; positive=set(); bad=0;anchor=None;amount_bad=0
    for row in frame.to_dict(orient="records"):
        d=date_of(row["date"]); returned.append(d)
        try:
            o,h,l,c,v=[number(row[k]) for k in ("open","high","low","close","volume")]
            valid=d is not None and all(x is not None and x>0 for x in (o,h,l,c,v)) and l<=min(o,c)<=max(o,c)<=h
        except (TypeError,ValueError):valid=False
        if not valid:bad+=1
        else:
            positive.add(d)
            if d==ANCHOR_DAY:anchor=abs(c-ANCHOR)<1e-6
        if "symbol" in row and str(row["symbol"]).lower() not in (SYMBOL,SYMBOL[2:]):bad+=1
        if "amount" in row and (number(row["amount"]) is None or number(row["amount"])<=0):amount_bad+=1
    duplicates=len(returned)-len(set(returned))
    ordered=None not in returned and returned==sorted(returned)
    events={d:d in positive for d in EVENTS}
    missing=need-positive; unexpected=positive-need
    exact=not missing and not unexpected
    halted_present=set(returned)&HALTED
    passed=exact and not bad and duplicates==0 and ordered and not halted_present and anchor is True and all(events.values())
    return {"status":"metadata_checks_passed" if passed else "metadata_checks_failed","fatal":not passed,
      "rows":len(returned),"market_sessions_derived":len(market),"expected_positive_dates":len(need),
      "observed_positive_dates":len(positive),"expected_sha256":date_sha(need),"observed_sha256":date_sha(positive),
      "missing_dates":sorted(missing)[:20],"missing_count":len(missing),"unexpected_dates":sorted(unexpected)[:20],"unexpected_count":len(unexpected),
      "known_halt_returned":sorted(halted_present),"exact_date_match":exact,
      "invalid_rows_or_code_flags":bad,"duplicate_rows":duplicates,"ascending_dates":ordered,
      "official_close_anchor_matches":anchor,"selected_event_rows_present":events,
      "amount_numeric_valid":("amount" in cols and amount_bad==0),"amount_units_verified":False,
      "symbol_column_present":"symbol" in cols,"actual_exchange_calendar_certified":False,
      "adjustment_factors_verified":False,"actual_account_conversion_verified":False,"execution_verified":False}
def worker(fn,send):
    import os
    fd=os.open(os.devnull,os.O_WRONLY);os.dup2(fd,1);os.dup2(fd,2);os.close(fd)
    try:
        frame=fn(symbol=SYMBOL,period="daily",start_date=START,end_date=END,adjust="")
        result=summary(frame);del frame;send.send(result)
    except BaseException as exc:
        msg=str(exc).lower()
        status="access_denied_or_rate_limit" if any(x in msg for x in ("403","429","forbidden","blacklist","captcha","blocked","rate limit")) else "provider_or_sdk_"+type(exc).__name__
        try:send.send({"status":status,"fatal":True})
        except BaseException:pass
    finally:send.close()
def bounded(fn,deadline=DEADLINE):
    ctx=mp.get_context("fork");recv,send=ctx.Pipe(False);child=ctx.Process(target=worker,args=(fn,send),daemon=True)
    child.start();send.close()
    try:
        if recv.poll(deadline):
            try:result=recv.recv()
            except EOFError:result={"status":"worker_exited_without_summary","fatal":True}
        else:result={"status":"hard_timeout","fatal":True}
    finally:
        if child.is_alive():child.kill()
        child.join(2);recv.close()
    if child.is_alive():return {"status":"worker_not_reaped","fatal":True}
    return result
def run(sdk,version,out,runner=bounded):
    result={"purpose":"FREE one successor event-window DATA AVAILABILITY ONLY","symbol":SYMBOL,"range":[START,END],"sources":SOURCES,"status":"not_started","api":API,"sdk_version":version,"provider_calls_started":0,"provider_call_budget":1,"raw_price_data_retained":False,"historical_methodology_verified":False,"limitations":["No full market or point-in-time universe/price-vintage verification.","No post-retirement settlement, position, tax, or actual liquidity/trade verification.","No raw quotes persisted, no returns; SDK internal HTTP calls/retries cannot be counted here. Zero script retries/fallback."]}
    def save():Path(out).write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    fn=getattr(sdk,API,None)
    if version!=PIN or not callable(fn):
        result["status"]="sdk_preflight_failed";save();return result
    try:
        params=inspect.signature(fn).parameters
        valid=all(k in params and params[k].kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD,inspect.Parameter.KEYWORD_ONLY) for k in ("symbol","period","start_date","end_date","adjust"))
    except (ValueError,TypeError):valid=False
    if not valid:result["status"]="sdk_signature_not_supported";save();return result
    result["provider_calls_started"]=1;result["status"]="started";save()
    result["result"]=runner(fn);result["status"]="stopped_on_failure" if result["result"]["fatal"] else "completed_one_successor_metadata_check";save();return result
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--output",default="free-successor-summary.json");args=p.parse_args()
    try:
        import akshare as sdk
        version=importlib.metadata.version("akshare")
    except Exception:
        Path(args.output).write_text('{"status":"sdk_import_failed","provider_calls_started":0}\n');sys.exit(1)
    sys.exit(0 if run(sdk,version,args.output)["status"]=="completed_one_successor_metadata_check" else 1)
