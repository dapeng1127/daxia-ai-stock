"""Phase 2 free public Sina via AKShare: exact session-set audit of two FIXED names.
No retries, no provider/endpoint switching after attempting access, no raw price persistence.
For isolated Ubuntu runner; local tests use fake providers. Not a backtest or investment advice.
"""
from __future__ import annotations
import argparse, contextlib, datetime as dt, importlib.metadata, inspect, io, json, math
import multiprocessing as mp
import hashlib
from pathlib import Path
import re, sys, time

SYMBOLS=("sh601398","sh601989")
START="20230101"; END="20250930"; RETIRED=SYMBOLS[1]; LAST_TRADE="2025-08-12"
API_ORDER=("stock_zh_a_hist_sina",)
PIN="1.20.97"
DEADLINE=25; MAX_CALLS=2
FACTBOOK="https://www.sse.com.cn/aboutus/publication/factbook/documents/c/10170563/files/9f33f39ecb1c4546a88ec88b81105434.pdf#page=118"
DELIST="https://www.sse.com.cn/disclosure/announcement/listing/stock/c/c_20250829_10790128.shtml"
LAST_NOTICE="https://www.sse.com.cn/regulation/supervision/dynamic/c/10841254/files/0320253c633a4093ac5606d4f5a512ca.pdf#page=81"
DOCS="https://github.com/akfamily/akshare/blob/main/docs/introduction.md"
REPO="https://github.com/akfamily/akshare"
ALIASES={"date":("date","日期","交易日期"),"open":("open","开盘"),"high":("high","最高"),"low":("low","最低"),"close":("close","收盘"),"volume":("volume","成交量"),"amount":("amount","成交额"),"symbol":("symbol","code","股票代码","代码")}
REQUIRED=("date","open","high","low","close","volume")

CALENDAR_SOURCES=[
 "https://www.sse.com.cn/disclosure/announcement/general/c/c_20221227_5714458.shtml",
 "https://www.sse.com.cn/disclosure/dealinstruc/closed/c/c_20231226_5733941.shtml",
 "https://www.sse.com.cn/disclosure/announcement/general/c/c_20241223_10767108.shtml",
]
HALT_SOURCE="https://www.sse.com.cn/disclosure/listedinfo/announcement/c/new/2024-09-10/601989_20240910_JFBC.pdf#page=1"
RESUME_SOURCE="https://file.finance.sina.com.cn/211.154.219.97%3A9494/MRGG/CNSESH_STOCK/2024/2024-9/2024-09-19/10487987.PDF#page=1"
MERGER_REPORT="https://static.sse.com.cn/stock/disclosure/announcement/c/202505/600150_20250508_RHRN.pdf#page=283"
CONVERSION="https://static.cninfo.com.cn/finalpage/2025-09-04/1224636675.PDF#page=1"
NEW_SHARES_LISTED="https://static.cninfo.com.cn/finalpage/2025-09-12/1224653312.PDF#page=1"
# Transcribed date intervals from official annual exchange closure notices; weekend makeup workdays remain closed.
CLOSURES=(
 ("2023-01-01","2023-01-02"),("2023-01-21","2023-01-27"),("2023-04-05","2023-04-05"),
 ("2023-04-29","2023-05-03"),("2023-06-22","2023-06-24"),("2023-09-29","2023-10-06"),
 ("2024-01-01","2024-01-01"),("2024-02-09","2024-02-17"),("2024-04-04","2024-04-06"),
 ("2024-05-01","2024-05-05"),("2024-06-10","2024-06-10"),("2024-09-15","2024-09-17"),
 ("2024-10-01","2024-10-07"),
 ("2025-01-01","2025-01-01"),("2025-01-28","2025-02-04"),("2025-04-04","2025-04-06"),
 ("2025-05-01","2025-05-05"),("2025-05-31","2025-06-02"),("2025-10-01","2025-10-08"),
)
# Public issuer report's two quoted close anchors; output boolean comparisons only, never raw bars.
PRICE_ANCHORS={"2024-08-05":5.51,"2024-09-02":4.98}
# Selected public corporate event dates (not claimed exhaustive action ledger).
DIVIDEND_DATES={"sh601398":["2023-07-14","2023-07-17","2024-07-15","2024-07-16","2025-01-06","2025-01-07","2025-07-11","2025-07-14"],
                "sh601989":["2024-07-31","2024-08-01","2025-06-17","2025-06-18"]}
def date_range(a,b):
    start,end=dt.date.fromisoformat(a),dt.date.fromisoformat(b)
    while start<=end:
        yield start
        start+=dt.timedelta(days=1)
def sessions(a,b):
    closed={d for start,end in CLOSURES for d in date_range(start,end)}
    return {d.isoformat() for d in date_range(a,b) if d.weekday()<5 and d not in closed}
def date_sha(s):
    return hashlib.sha256(("\n".join(sorted(s))+"\n").encode()).hexdigest()
def market_audit(symbol,returned,positive,closes):
    market=sessions("2023-01-01","2025-09-30")
    halted=sessions("2024-09-03","2024-09-18") if symbol==RETIRED else set()
    after={d for d in market if d>LAST_TRADE} if symbol==RETIRED else set()
    expected=market-halted-after
    missing=expected-positive;extra=positive-expected
    unexplained_returned=returned-market
    returned_halt=returned&halted
    comparisons={d:(None if d not in closes else abs(closes[d]-v)<1e-6) for d,v in PRICE_ANCHORS.items()} if symbol==RETIRED else {}
    events={d:d in positive for d in DIVIDEND_DATES[symbol]}
    return dict(derived_exchange_sessions_through_request=len(market),known_suspend_dates=sorted(halted),
        expected_positive_trade_dates=len(expected),expected_date_set_sha256=date_sha(expected),
        observed_positive_trade_dates=len(positive),observed_date_set_sha256=date_sha(positive),
        missing_expected_date_count=len(missing),missing_expected_dates_first_20=sorted(missing)[:20],
        unexpected_positive_date_count=len(extra),unexpected_positive_dates_first_20=sorted(extra)[:20],
        returned_non_exchange_date_count=len(unexplained_returned),returned_non_exchange_dates_first_20=sorted(unexplained_returned)[:20],
        returned_known_suspended_date_count=len(returned_halt),positive_known_suspended_date_count=len(positive&halted),
        expected_after_last_trade_market_sessions=len(after),suspension_absence_matches=(not bool(positive&halted)) if symbol==RETIRED else None,
        exact_positive_date_match=(not missing and not extra),published_raw_close_anchor_matches=comparisons,
        dividend_record_and_ex_date_rows_present=events,dividend_adjustment_or_total_return_verified=False,
        reference="Market date set derived from published annual holiday schedules + weekdays and documented issuer suspension. Extraordinary unlisted closures not independently audited; exact date match is not a complete corporate-action/price validation.")
def calendar_meta():
    market=sessions("2023-01-01","2025-09-30")
    return dict(source_notices=CALENDAR_SOURCES,annual_expected={str(y):len(sessions(f"{y}-01-01",f"{y}-12-31")) for y in (2023,2024,2025)},
        full_window_expected=len(market),before_retirement_market_sessions=sum(d<=LAST_TRADE for d in market),
        public_halt_source=HALT_SOURCE,public_resume_source=RESUME_SOURCE,public_raw_close_anchors_source=MERGER_REPORT,
        conversion_notice=CONVERSION,new_share_listing_notice=NEW_SHARES_LISTED,
        historical_methodology_verified=False)
def offline_reconcile(source):
    """Read prior metadata only. Equality of counts is not equality of dates."""
    out=[]
    if source.get("status")!="completed_two_price_metadata_checks":raise ValueError("unexpected prior artifact")
    for x in source["results"]:
        symbol=x["symbol"]
        if symbol not in SYMBOLS:raise ValueError("wrong sample")
        a=market_audit(symbol,set(),set(),{})
        expected=a["expected_positive_trade_dates"]
        out.append(dict(symbol=symbol,observed_row_count=x["rows"],observed_positive_valid_count=x["positive_volume_valid_ohlc_rows"],
            expected_positive_date_count=expected,counts_equal=x["rows"]==x["positive_volume_valid_ohlc_rows"]==expected,
            calendar_market_date_count=a["derived_exchange_sessions_through_request"],known_suspend_dates=a["known_suspend_dates"],
            expected_after_last_trade_market_sessions=a["expected_after_last_trade_market_sessions"],
            date_set_equality_verified=False,existing_source_is_aggregate_only=True))
    return dict(label="ACTUAL PRIOR AGGREGATE + OFFICIAL DERIVED COUNTS ONLY; exact day set not yet compared",
                prior_run_id="51927198083",prior_artifact_id="17903497617",calendar=calendar_meta(),samples=out)
def select_api(sdk):
    """Preflight only; never calls any provider and does not accept unknown signatures."""
    for n in API_ORDER:
        fn=getattr(sdk,n,None)
        if not callable(fn):continue
        try:
            params=inspect.signature(fn).parameters
            if all(k in params and params[k].kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
                   for k in ("symbol","period","start_date","end_date","adjust")):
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
    dates=[];trades=[];closes={};invalid_dates=weekends=outside=bad_ohlc=bad_volume=zero_volume=bad_amount=wrong_code=0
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
            trades.append(d);closes[d]=cl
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
    audit=market_audit(symbol,set(dates),set(trades),closes)
    price_pass=not invalid and not flag and audit["exact_positive_date_match"] and audit["returned_non_exchange_date_count"]==0 and all(v is True for v in audit["published_raw_close_anchor_matches"].values())
    turnover_ok="amount" in cmap and not bad_amount and bool(trades)
    return {"symbol":symbol,"status":"price_metadata_checks_passed" if price_pass else "price_metadata_checks_failed",
            "fatal":not price_pass,"calendar_set_audit":audit,"rows":len(frame),"start_target":start,"end_target":end,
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
        raw=fn(symbol=symbol,period="daily",start_date=START,end_date=END,adjust="")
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
    result={"purpose":"FREE HISTORICAL COHORT SESSION SET AND PUBLIC CLOSE ANCHOR AUDIT ONLY — no backtest/profitability or full-market claim",
            "status":"not_started","calendar_reference":calendar_meta(),"free_public_source":"Sina via AKShare open-source client; no paid access, signup or credentials",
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
    if version!=PIN:
        result["status"]="stopped_unexpected_sdk_version_before_request";save();return 1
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
    parser=argparse.ArgumentParser();parser.add_argument("--output",type=Path,default=Path("free-calendar-summary.json"));parser.add_argument("--prior-metadata",type=Path)
    args=parser.parse_args()
    if args.prior_metadata:
        report=offline_reconcile(json.loads(args.prior_metadata.read_text(encoding="utf-8")))
        args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8");return 0
    try:
        v=importlib.metadata.version("akshare")
        if v!=PIN:
            args.output.write_text(json.dumps({"purpose":"FREE DATA AVAILABILITY ONLY","status":"sdk_version_not_pinned","sdk_installed":v,"provider_calls_started":0})+"\n");return 1
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            import akshare as ak
    except Exception:
        args.output.write_text(json.dumps({"purpose":"FREE DATA AVAILABILITY ONLY","status":"sdk_not_installed_or_import_failed","provider_calls_started":0})+"\n",encoding="utf-8")
        return 1
    return run_pilot(ak,args.output,v)
if __name__=="__main__":sys.exit(main())
