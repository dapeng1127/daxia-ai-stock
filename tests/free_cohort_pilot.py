"""Free public Sina via AKShare: two FIXED names, availability metadata only.
No retries, no provider/endpoint switching after attempting access, no raw price persistence.
For isolated Ubuntu runner; local tests use fake providers. Not a backtest or investment advice.
"""
from __future__ import annotations
import argparse, contextlib, datetime as dt, importlib.metadata, inspect, io, json, math
import multiprocessing as mp
from pathlib import Path
import re, sys, time

SYMBOLS=("sh601398","sh601989")
START="20230101"; END="20250930"; RETIRED=SYMBOLS[1]; LAST_TRADE="2025-08-12"
API_ORDER=("stock_zh_a_hist_sina","stock_zh_a_daily")
DEADLINE=25; MAX_CALLS=2
FACTBOOK="https://www.sse.com.cn/aboutus/publication/factbook/documents/c/10170563/files/9f33f39ecb1c4546a88ec88b81105434.pdf#page=118"
DELIST="https://www.sse.com.cn/disclosure/announcement/listing/stock/c/c_20250829_10790128.shtml"
LAST_NOTICE="https://www.sse.com.cn/regulation/supervision/dynamic/c/10841254/files/0320253c633a4093ac5606d4f5a512ca.pdf#page=81"
DOCS="https://github.com/akfamily/akshare/blob/main/docs/introduction.md"
REPO="https://github.com/akfamily/akshare"
ALIASES={"date":("date","日期","交易日期"),"open":("open","开盘"),"high":("high","最高"),"low":("low","最低"),"close":("close","收盘"),"volume":("volume","成交量"),"amount":("amount","成交额"),"symbol":("symbol","code","股票代码","代码")}
REQUIRED=("date","open","high","low","close","volume")

def select_api(sdk):
    """Preflight only; never calls any provider and does not accept unknown signatures."""
    for n in API_ORDER:
        fn=getattr(sdk,n,None)
        if not callable(fn):continue
        try:
            params=inspect.signature(fn).parameters
            if all(k in params and params[k].kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
                   for k in ("symbol","start_date","end_date","adjust")):
                return n,fn
        except (TypeError,ValueError):
            continue
    return None,None

def day(v):
    if isinstance(v,dt.datetime):v=v.date()
    if isinstance(v,dt.date):return v.isoformat()
    if not isinstance(v,str):return None
    s=v.strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}",s):return dt.date.fromisoformat(s).isoformat()
        if re.fullmatch(r"\d{8}",s):return dt.datetime.strptime(s,"%Y%m%d").date().isoformat()
    except ValueError:pass
    return None

def num(v):
    try:
        if isinstance(v,bool):return None
        n=float(v)
        return n if math.isfinite(n) else None
    except (TypeError,ValueError,OverflowError):return None

def classify_error(e):
    msg=str(e).lower()
    if isinstance(e,TimeoutError) or any(x in msg for x in ("timed out","timeout","超时")):return "provider_timeout"
    if any(x in msg for x in ("403","429","forbidden","blacklist","access denied","rate limit","blocked","captcha","黑名单","限流","拒绝","验证码")):return "access_denied_or_rate_limit"
    return "provider_or_sdk_"+type(e).__name__

def summary(frame,symbol):
    # Raw content stays in this process; aggregate counts/dates only. Do not export row/code list or prices.
    if frame is None or not hasattr(frame,"columns") or not hasattr(frame,"to_dict"):
        return {"status":"invalid_response_type","fatal":True,"symbol":symbol}
    if len(frame)==0:return {"status":"empty_response","fatal":True,"symbol":symbol,"rows":0}
    if len(frame)>1100:return {"status":"row_cap_exceeded","fatal":True,"symbol":symbol,"rows":len(frame)}
    columns=[str(c).strip().lower() for c in frame.columns]
    if len(columns)!=len(set(columns)):return {"status":"duplicate_columns","fatal":True,"symbol":symbol,"rows":len(frame)}
    cmap={}
    for k,aliases in ALIASES.items():
        matches=[i for i,v in enumerate(columns) if v in aliases]
        if len(matches)>1:return {"status":"ambiguous_column","fatal":True,"symbol":symbol,"rows":len(frame),"field":k}
        if matches:cmap[k]=frame.columns[matches[0]]
    missing=[k for k in REQUIRED if k not in cmap]
    if missing:return {"status":"missing_required_fields","fatal":True,"symbol":symbol,"rows":len(frame),"missing":missing}
    start,end=day(START),day(END)
    dates=[];trades=[];invalid_dates=weekends=outside=bad_ohlc=bad_volume=zero_volume=bad_amount=wrong_code=0
    for row in frame.to_dict(orient="records"):
        d=day(row[cmap["date"]])
        if not d:invalid_dates+=1
        else:
            dates.append(d)
            if dt.date.fromisoformat(d).weekday()>=5:weekends+=1
            if not start<=d<=end:outside+=1
        vals=[num(row[cmap[k]]) for k in ("open","high","low","close")]
        price_ok=all(v is not None and v>0 for v in vals)
        if price_ok:
            op,hi,lo,cl=vals
            price_ok=lo<=min(op,cl)<=max(op,cl)<=hi
        if not price_ok:bad_ohlc+=1
        vol=num(row[cmap["volume"]])
        if vol is None or vol<0:bad_volume+=1
        elif vol==0:zero_volume+=1
        if "amount" in cmap:
            a=num(row[cmap["amount"]])
            if a is None or a<0 or (vol is not None and vol>0 and a<=0):bad_amount+=1
        if "symbol" in cmap:
            code=str(row[cmap["symbol"]]).lower().strip()
            if code not in (symbol,symbol[2:]):wrong_code+=1
        if d and start<=d<=end and dt.date.fromisoformat(d).weekday()<5 and price_ok and vol is not None and vol>0:
            trades.append(d)
    earliest=min(dates,default=None);latest=max(dates,default=None)
    first_trade=min(trades,default=None);last_trade=max(trades,default=None)
    dupes=len(dates)-len(set(dates))
    invalid=bool(invalid_dates or weekends or outside or dupes or bad_ohlc or bad_volume or wrong_code)
    is_retired=symbol==RETIRED
    after_rows=sum(d>LAST_TRADE for d in dates) if is_retired else None
    after_trades=sum(d>LAST_TRADE for d in trades) if is_retired else None
    retired_expectation=(last_trade==LAST_TRADE and after_rows==0) if is_retired else None
    starts_near=bool(first_trade and (dt.date.fromisoformat(first_trade)-dt.date.fromisoformat(start)).days<=7)
    ends_near=(retired_expectation if is_retired else last_trade==end)
    flag=not (starts_near and ends_near and bool(trades))
    price_pass=not invalid and not flag
    turnover_ok="amount" in cmap and not bad_amount and bool(trades)
    return {"symbol":symbol,"status":"price_metadata_checks_passed" if price_pass else "price_metadata_checks_failed",
            "fatal":not price_pass,"rows":len(frame),"start_target":start,"end_target":end,
            "first_returned_date":earliest,"last_returned_date":latest,
            "first_positive_volume_valid_ohlc_date":first_trade,"last_positive_volume_valid_ohlc_date":last_trade,
            "positive_volume_valid_ohlc_rows":len(trades),"duplicate_dates":dupes,"invalid_dates":invalid_dates,
            "weekend_rows":weekends,"outside_request_rows":outside,"ascending_dates":dates==sorted(dates),
            "invalid_ohlc_rows":bad_ohlc,"invalid_volume_rows":bad_volume,"zero_volume_rows":zero_volume,
            "symbol_column_present":"symbol" in cmap,"wrong_code_rows":wrong_code,
            "amount_column_present":"amount" in cmap,"invalid_amount_rows":bad_amount if "amount" in cmap else None,
            "provider_reported_amount_numeric_coverage_check":turnover_ok,
            "amount_unit_provenance_verified":False,
            "first_valid_trade_within_seven_calendar_days_of_start":starts_near,
            "active_expected_last_requested_session_match":(last_trade==end) if not is_retired else None,
            "retired_expected_last_trade":LAST_TRADE if is_retired else None,
            "rows_after_official_retired_last_trade":after_rows,
            "positive_volume_trade_rows_after_official_retired_last_trade":after_trades,
            "retired_expectation_matches":retired_expectation,
            "actual_exchange_calendar_validated":False,"full_session_coverage_claimed":False,
            "raw_adjustment_parameter_requested":"","raw_adjustment_independently_verified":False,
            "note":"Only provider-date and plausible numerical checks; no verified daily exchange calendar, adjustment/corporate-action provenance or authenticated point-in-time data."}

def _worker(fn,symbol,send):
    # Use OS file descriptors so third-party printed output cannot leak raw rows/error details.
    import os
    devnull=os.open(os.devnull,os.O_WRONLY)
    os.dup2(devnull,1);os.dup2(devnull,2);os.close(devnull)
    try:
        # Exactly one outer call in this child; never retry.
        raw=fn(symbol=symbol,start_date=START,end_date=END,adjust="")
        result=summary(raw,symbol)
        del raw
        send.send(result)
    except BaseException as e:
        try:send.send({"symbol":symbol,"status":classify_error(e),"fatal":True})
        except BaseException:pass
    finally:send.close()

def bounded(fn,symbol,deadline):
    ctx=mp.get_context("fork") # GitHub Ubuntu; no nested processes/concurrency across tickers.
    recv,send=ctx.Pipe(False)
    child=ctx.Process(target=_worker,args=(fn,symbol,send),daemon=True)
    child.start();send.close()
    result=None
    try:
        if recv.poll(deadline):
            try:result=recv.recv()
            except EOFError:result={"symbol":symbol,"status":"worker_exited_without_summary","fatal":True}
        else:
            result={"symbol":symbol,"status":"hard_timeout","fatal":True}
    finally:
        # Hard stop; don't start next call until this worker is reaped. No retry.
        if child.is_alive():child.kill()
        child.join(2)
        recv.close()
    if child.is_alive():return {"symbol":symbol,"status":"worker_not_reaped","fatal":True}
    return result

def run_pilot(sdk,out,version="unknown",deadline=DEADLINE,runner=bounded):
    result={"purpose":"FREE HISTORICAL COHORT PRICE AVAILABILITY ONLY — no backtest, methodology/profitability or full-market claim",
            "status":"not_started","free_public_source":"Sina via AKShare open-source client; no paid access, signup or credentials",
            "akshare_version":version,"api":None,"symbols_requested":list(SYMBOLS),"provider_call_budget":MAX_CALLS,
            "provider_calls_started":0,"worker_summaries_received":0,
            "requested_range":[day(START),day(END)], "factbook_2019_source":FACTBOOK,
            "historical_snapshot_context":"2018 year-end Shanghai exchange circulating market-cap top 50; 601398 rank 1, 601989 rank 43; not a full exchange/member universe. Publication in 2019 means any retrospective strategy must start after verified publication date.",
            "retired_delisting_2025_09_05_notice":DELIST,"retired_last_trading_2025_08_12_source":LAST_NOTICE,
            "akshare_docs":DOCS,"akshare_repo":REPO,"results":[],"limitations":[
                "Two outer SDK calls maximum, strictly sequential. AKShare implementation may issue multiple internal HTTP requests or internal retries; these cannot be counted or bounded here. No script-level retry, fallback, proxy or alternate endpoint after any attempted access.",
                "Public free client/source does not establish redistribution rights; only counts, quality flags and date metadata are retained; no raw prices, lookup lists or return calculations.",
                "Exact exchange-calendar coverage, revision-vintage point-in-time prices, corporate actions, adjustment correctness, turnover units and total-return series are not authenticated.",
                "Historical cohort is two selected Shanghai names, not survivor-free PIT index or whole A-share coverage; no US coverage.",
                "Retired ticker is not replaced with a current survivor. Expected absence after official last trading date is checked, not filled or treated as zero-return. No delisting proceeds or share conversion model." ]}
    out=Path(out)
    def save():out.write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    save()
    n,fn=select_api(sdk)
    if fn is None:
        result["status"]="stopped_no_compatible_api_before_request";save();return 1
    result["api"]=n;result["selected_signature_parameters"]=[{"name":k,"kind":v.kind.name} for k,v in inspect.signature(fn).parameters.items()];result["status"]="running";save()
    for symbol in SYMBOLS:
        if result["provider_calls_started"]>=MAX_CALLS:break
        result["provider_calls_started"]+=1;result["current_symbol"]=symbol;save()
        try:one=runner(fn,symbol,deadline)
        except BaseException as e:
            one={"symbol":symbol,"status":classify_error(e),"fatal":True}
        if one["status"] not in ("hard_timeout","worker_not_reaped","worker_exited_without_summary"):
            result["worker_summaries_received"]+=1
        result["results"].append(one);result["current_symbol"]=None
        if one.get("fatal",True):
            result["status"]="stopped_on_first_failure";save();return 1
        save()
    result["status"]="completed_two_price_metadata_checks" if len(result["results"])==2 else "stopped_incomplete"
    save();return 0 if result["status"]=="completed_two_price_metadata_checks" else 1

def main():
    parser=argparse.ArgumentParser();parser.add_argument("--output",type=Path,default=Path("free-cohort-summary.json"))
    args=parser.parse_args()
    try:
        v=importlib.metadata.version("akshare")
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            import akshare as ak
    except Exception:
        args.output.write_text(json.dumps({"purpose":"FREE DATA AVAILABILITY ONLY","status":"sdk_not_installed_or_import_failed","provider_calls_started":0})+"\n",encoding="utf-8")
        return 1
    return run_pilot(ak,args.output,v)
if __name__=="__main__":sys.exit(main())
