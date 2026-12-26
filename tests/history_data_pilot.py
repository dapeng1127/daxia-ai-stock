"""One-session, bounded BaoStock availability probe. NO BACKTEST OR RETURNS.
Runner only: pinned official SDK; no retries, no raw rows written. Synthetic unit tests inject SDK.
"""
from __future__ import annotations
import argparse
from contextlib import redirect_stdout, redirect_stderr
import io
import importlib.metadata
import json
import math
import re
import signal
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

PIN = "0.9.4"
DATES = ("2018-07-02", "2024-01-02")
RETIRED = "sz.000979"
ACTIVE = ("sh.600000", "sz.000001")
FIELDS = "date,code,open,high,low,close,preclose,volume,amount,adjustflag,tradestatus,isST"
MAX_QUERIES = 8
DEADLINE = 20
SOURCE = "https://baostock.com/mainContent?file=pythonAPI.md"
NOTICE = "https://www.szse.cn/disclosure/notice/t20190110_564017.html"
BLACKLIST = "https://www.baostock.com/blacklist"

class StopPilot(Exception):
    def __init__(self, phase, category, code=None):
        super().__init__(category)
        self.phase, self.category, self.code = phase, category, code

# BaseException prevents an SDK 'except Exception' from trying to recover after our own timeout.
class HardTimeout(BaseException):
    pass

def check_response(rs, phase):
    # Never print provider error messages, which might contain network identity, credentials or raw rows.
    code = getattr(rs, "error_code", None)
    if str(code) != "0":
        msg = str(getattr(rs, "error_msg", "") or "").lower()
        category = ("blacklist_or_denied" if any(w in msg for w in ("blacklist","forbidden","黑名单","禁止","拒绝","封禁"))
                    else "timeout" if any(w in msg for w in ("timed out","timeout","超时"))
                    else "provider_error")
        safe_code = str(code) if re.fullmatch(r"[A-Za-z0-9_\-]{1,24}", str(code)) else None
        raise StopPilot(phase, category, safe_code)

def bounded(phase, fn, seconds=DEADLINE):
    def alarm(_sig, _frame):
        raise HardTimeout()
    old = signal.signal(signal.SIGALRM, alarm)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        # BaoStock prints login/protocol messages; discard those, never emit raw provider text.
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return fn()
    except HardTimeout:
        raise StopPilot(phase, "timeout") from None
    except StopPilot:
        raise
    except TimeoutError:
        raise StopPilot(phase, "timeout") from None
    except Exception as ex:
        # Class name only; don't expose external service exception messages.
        raise StopPilot(phase, "sdk_exception_" + type(ex).__name__) from None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)

def canonical(s):
    try:
        return date.fromisoformat(s).isoformat() == s
    except (ValueError, TypeError):
        return False

def valid_code(s):
    return bool(re.fullmatch(r"(?:sh|sz)\.\d{6}", s or ""))

def finite(s):
    try:
        return math.isfinite(float(s))
    except (ValueError, TypeError, OverflowError):
        return False

def collect(rs, required, limit, phase):
    check_response(rs, phase)
    fields = [str(x).lower() for x in getattr(rs, "fields", [])]
    if len(fields) != len(set(fields)) or not set(required) <= set(fields):
        raise StopPilot(phase, "unexpected_fields")
    rows = []
    while True:
        check_response(rs, phase)
        more = rs.next()
        check_response(rs, phase)
        if not more:
            break
        if len(rows) >= limit:
            raise StopPilot(phase, "row_cap_exceeded")
        vals = rs.get_row_data()
        check_response(rs, phase)
        if len(vals) != len(fields):
            raise StopPilot(phase, "malformed_row")
        rows.append(dict(zip(fields, vals)))
    return rows

def calendar_summary(rows, year):
    first, last = f"{year}-01-01", f"{year}-12-31"
    ds = [r["calendar_date"] for r in rows]
    complete = (len(ds) == (date(year+1,1,1)-date(year,1,1)).days and
                all(canonical(d) for d in ds) and ds == sorted(set(ds)) and
                ds and ds[0] == first and ds[-1] == last)
    state_ok = all(r["is_trading_day"] in ("0","1") for r in rows)
    trading = {r["calendar_date"] for r in rows if r["is_trading_day"] == "1"}
    # Weekends should not be securities trading days; the source calendar is for Shanghai/Shenzhen only.
    weekend = sum(date.fromisoformat(d).weekday() >= 5 for d in trading if canonical(d))
    snap = DATES[0 if year == 2018 else 1]
    summary = dict(requested_year=year, row_count=len(rows), calendar_complete=bool(complete),
                   values_valid=state_ok, duplicate_count=len(ds)-len(set(ds)),
                   trading_day_count=len(trading), weekend_open_count=weekend,
                   snapshot_requested_trade_date=snap, snapshot_is_marked_trading=snap in trading,
                   first_trading=min(trading,default=None),last_trading=max(trading,default=None))
    good=bool(complete and state_ok and not weekend and snap in trading)
    return summary,trading,good

def snapshot_summary(rows, day):
    ids = [r["code"] for r in rows]
    statuses=Counter(r["tradestatus"] for r in rows)
    members=set(ids)
    invalid=sum(not valid_code(c) for c in ids)
    # Not a classification of equities: these prefixes look like index codes and may be returned.
    indexlike=sum(c.startswith(("sh.000","sz.399")) for c in ids if valid_code(c))
    expected={RETIRED:day==DATES[0], ACTIVE[0]:True, ACTIVE[1]:True}
    found={i:i in members for i in expected}
    return dict(requested_asof=day, row_count=len(rows), unique_codes=len(members),
                duplicate_count=len(ids)-len(members), invalid_exchange_code_count=invalid,
                sh_count=sum(c.startswith("sh.") for c in ids),sz_count=sum(c.startswith("sz.") for c in ids),
                indexlike_prefix_count=indexlike,
                trade_status_counts={"0":statuses["0"],"1":statuses["1"],"other":sum(v for k,v in statuses.items() if k not in ("0","1"))},
                expected_membership=expected, observed_membership=found, expected_membership_matches=found==expected,
                selected_member_status={i:next((r["tradestatus"] for r in rows if r["code"]==i),None) for i in expected},
                no_issuer_names_or_unselected_codes_exported=True,
                note="Snapshot date is request parameter, not an independently proven historical publication timestamp.",
                quality_pass=bool(rows and not invalid and len(ids)==len(members) and found==expected and
                                  set(statuses)<= {"0","1"} and any(c.startswith("sh.") for c in ids) and any(c.startswith("sz.") for c in ids)))

def bars_summary(rows, code, year, flag, trading, snapshot_date):
    dates=[r["date"] for r in rows]
    invalid_dates=sum(not canonical(d) or d not in trading for d in dates)
    mismatches=sum(r["code"]!=code for r in rows)
    flags=Counter(r["adjustflag"] for r in rows)
    statuses=Counter(r["tradestatus"] for r in rows)
    bad_ohlc=bad_amount=bad_st=0
    traded_dates=[]
    for r in rows:
        if r["tradestatus"]!="1":
            # Listed suspensions can contain blank/zero price or volume; report separately, never use as valid trade.
            continue
        traded_dates.append(r["date"])
        vals=[r[k] for k in ("open","high","low","close","preclose")]
        if not all(finite(v) and float(v)>0 for v in vals):
            bad_ohlc+=1
        else:
            op, hi, lo, cl, _=map(float, vals)
            if not lo <= min(op,cl) <= max(op,cl) <= hi:
                bad_ohlc+=1
        if not all(finite(r[k]) and float(r[k])>=0 for k in ("volume","amount")):
            bad_amount+=1
        if r["isst"] not in ("0","1"):
            bad_st+=1
    valid_dates=[d for d in dates if canonical(d)]
    earliest=min(valid_dates, default=None);latest=max(valid_dates, default=None)
    expected_span={d for d in trading if earliest and latest and earliest<=d<=latest}
    missing_span=len(expected_span-set(dates))
    # Retired example may cease before year end; absence after last trading doesn't itself prove delisting date.
    expected_year_end = max(trading,default=None)
    is_retired=code==RETIRED
    reaches_end=(latest==expected_year_end)
    full_known_year = set(dates)==trading
    fresh_ok=(bool(latest and earliest) and (True if is_retired else full_known_year))
    return dict(requested_code=code, requested_year=year, requested_adjustflag=flag,
                adjustment_label={"3":"unadjusted (raw)","2":"forward-adjusted per API"}[flag],
                row_count=len(rows), duplicate_count=len(dates)-len(set(dates)),sorted_dates=dates==sorted(dates),
                wrong_date_or_nontrading_calendar_count=invalid_dates,wrong_code_rows=mismatches,
                observed_adjustflags={k:flags[k] for k in ("1","2","3") if k in flags},
                unexpected_adjustflag_count=sum(v for k,v in flags.items() if k!=flag),
                trade_status_counts={"0":statuses["0"],"1":statuses["1"],"other":sum(v for k,v in statuses.items() if k not in ("0","1"))},
                invalid_traded_ohlc_rows=bad_ohlc,invalid_traded_volume_or_amount_rows=bad_amount,invalid_traded_st_flag_rows=bad_st,
                first_session=earliest, last_session=latest, first_actual_trade=min(traded_dates,default=None),
                last_actual_trade=max(traded_dates,default=None), first_requested_snapshot_session=snapshot_date,
                has_snapshot_session=snapshot_date in set(dates),expected_year_end_session=expected_year_end,
                reaches_calendar_year_end=reaches_end, full_calendar_year_sessions_returned=full_known_year,
                missing_sessions_inside_returned_span=missing_span,
                quality_pass=bool(rows and traded_dates and dates==sorted(set(dates)) and not invalid_dates and
                                  not mismatches and set(flags)=={flag} and set(statuses)<= {"0","1"} and
                                  not(bad_ohlc or bad_amount or bad_st or missing_span) and fresh_ok),
                note="No price values or returns exported. Forward-adjusted flag alone does not establish point-in-time adjustment or total return.",
                _dates=set(dates))

def run_pilot(sdk, out, installed_version=PIN, deadline=DEADLINE):
    out=Path(out)
    report=dict(purpose="HISTORICAL DATA AVAILABILITY PILOT ONLY; not backtest or historical profitability",
                status="not_started", scope="Shanghai and Shenzhen only; may include indices and non-common-stock instruments; excludes Beijing; cannot establish full A-share or US coverage",
                source_docs=SOURCE, access_policy=BLACKLIST, retired_example_notice=NOTICE,
                sdk_expected=PIN,sdk_installed=installed_version, session_login_attempts=0, logout_attempts=0,
                query_budget=MAX_QUERIES, queries_started=0, queries_completed=0, completed_operations=[], findings=[],
                limitations=["No source-authentication of historical publication timestamp, point-in-time list revision, corporate actions or total-return adjustments.",
                             "Two fixed snapshots and three fixed codes do not establish survival-bias-free full-market membership.",
                             "No API retries or parallel calls; no raw prices, issuer names or full code list retained or uploaded.",
                             "Retired ticker expectation is present on the first snapshot, absent on the later snapshot; this is not an exact delisting-date inference.",
                             "No orders, model performance, backtest or historical profitability computed."])
    def write():
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)+"\n",encoding="utf-8")
    def request(phase, make, required, limit):
        if report["queries_started"]>=MAX_QUERIES:
            raise StopPilot(phase,"query_budget_exhausted")
        report["queries_started"]+=1
        report["current_operation"]=phase;write()
        result=bounded(phase,lambda:collect(make(),required,limit,phase),deadline)
        report["queries_completed"]+=1
        report["completed_operations"].append(phase);write()
        return result
    write()
    try:
        if installed_version!=PIN:
            raise StopPilot("preflight","sdk_version_not_pinned")
        report["status"]="running"
        report["current_operation"]="login";report["session_login_attempts"]=1;write()
        bounded("login",lambda:check_response(sdk.login(),"login"),deadline)
        report["completed_operations"].append("login");write()
        calendar={}
        for day in DATES:
            year=int(day[:4]);phase=f"calendar_{year}"
            rows=request(phase,lambda y=year:sdk.query_trade_dates(start_date=f"{y}-01-01",end_date=f"{y}-12-31"),("calendar_date","is_trading_day"),370)
            stats,trading,good=calendar_summary(rows,year)
            report["findings"].append({"type":"calendar",**stats});write()
            if not good:
                raise StopPilot(phase,"calendar_quality_failure")
            calendar[year]=trading
            phase=f"snapshot_{day}"
            rows=request(phase,lambda d=day:sdk.query_all_stock(day=d),("code","tradestatus"),20000)
            stats=snapshot_summary(rows,day)
            report["findings"].append({"type":"snapshot",**stats});write()
            # Bad schema or error already stopped. A membership mismatch is a useful measured negative,
            # not an API error: keep the requested bounded pilot, flag at the end.
            if not rows or stats["invalid_exchange_code_count"] or stats["duplicate_count"] or stats["trade_status_counts"]["other"]:
                raise StopPilot(phase,"snapshot_quality_failure")
        raw_sessions={}
        for code,year,flag in [(RETIRED,2018,"3"),(ACTIVE[0],2024,"3"),(ACTIVE[1],2024,"3"),(ACTIVE[0],2024,"2")]:
            phase=f"bars_{code}_{year}_{flag}"
            rows=request(phase,lambda c=code,y=year,f=flag:sdk.query_history_k_data_plus(c,FIELDS,
                         start_date=f"{y}-01-01",end_date=f"{y}-12-31",frequency="d",adjustflag=f),
                         tuple(FIELDS.lower().split(",")),370)
            stats=bars_summary(rows,code,year,flag,calendar[year],DATES[0 if year==2018 else 1])
            sessions=stats.pop("_dates")
            if flag=="3":
                raw_sessions[code]=sessions
            else:
                stats["same_sessions_as_raw"]=sessions==raw_sessions[code]
                stats["quality_pass"]=stats["quality_pass"] and stats["same_sessions_as_raw"]
            report["findings"].append({"type":"bars",**stats});write()
            # No more requests on malformed records. Missing active alignment or retired coverage is
            # an availability finding, not a fabricated success.
            if stats["wrong_date_or_nontrading_calendar_count"] or stats["wrong_code_rows"] or stats["duplicate_count"] or stats["unexpected_adjustflag_count"] or stats["trade_status_counts"]["other"]:
                raise StopPilot(phase,"bar_identity_or_calendar_failure")
        report["current_operation"]="logout";report["logout_attempts"]=1;write()
        # Explicit logout on successful collection only. On error, no further SDK calls; process exits.
        bounded("logout",lambda:check_response(sdk.logout(),"logout"),deadline)
        report["completed_operations"].append("logout")
        full=all(x.get("quality_pass",True) for x in report["findings"])
        report["status"]="completed_quality_checks_passed" if full else "completed_with_data_quality_flags"
        report["current_operation"]=None;write()
        return 0 if full else 2
    except StopPilot as err:
        report["status"]="stopped";report["stop"]={"phase":err.phase,"category":err.category,"provider_code":err.code}
        report["current_operation"]=None;write()
        return 1
    except Exception as exc:
        report["status"]="stopped";report["stop"]={"phase":report.get("current_operation"),"category":"local_validation_exception_"+type(exc).__name__}
        report["current_operation"]=None;write()
        return 1

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--output",type=Path,default=Path("historical-data-pilot.json"))
    args=p.parse_args()
    try:
        v=importlib.metadata.version("baostock")
    except importlib.metadata.PackageNotFoundError:
        args.output.write_text(json.dumps({"purpose":"DATA AVAILABILITY ONLY","status":"sdk_not_installed","session_login_attempts":0,"queries_started":0})+"\n")
        return 1
    # No connection if version is not strictly pinned; import only after pin check.
    if v!=PIN:
        args.output.write_text(json.dumps({"purpose":"DATA AVAILABILITY ONLY","status":"sdk_version_not_pinned","sdk_installed":v,"session_login_attempts":0,"queries_started":0})+"\n")
        return 1
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            import baostock as bs
    except Exception:
        args.output.write_text(json.dumps({"purpose":"DATA AVAILABILITY ONLY","status":"sdk_import_failed","session_login_attempts":0,"queries_started":0})+"\n")
        return 1
    return run_pilot(bs,args.output,v)
if __name__=="__main__":
    sys.exit(main())
