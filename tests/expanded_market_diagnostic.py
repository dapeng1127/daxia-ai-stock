"""Independent, preselected real-market diagnostics. Never changes acceptance gates.
Run at repository root: python tests/expanded_market_diagnostic.py US
Reports only metadata; no market data, credentials, orders, alerts or exports leave temp dirs.
"""
from __future__ import annotations
import argparse, hashlib, json, os, re, sys, tempfile, time
from pathlib import Path
from collections import Counter
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))
from daxia.market_data import connect
from daxia.market_fetch import _symbols, discover_and_register_symbols, update_existing_symbols
from live_batch_acceptance import verify_offline, code_regression

SIZE=100
MINIMUM=100
BATCH=5
BASE="cc00582ea34648e57635fcabc3c98e0b717dcb80"
SEED="daxia-independent-expanded-v1-51758953278"
BOARD_MINIMUM={"SH_MAIN":1000,"STAR":300,"SZ_MAIN":1000,"GEM":800,"BJ_92":100}
BOARD_QUOTA={"SH_MAIN":30,"STAR":15,"SZ_MAIN":25,"GEM":20,"BJ_92":10}
RATE=re.compile(r"rate[ -]?limit|too many requests|(?:http(?: error)?\s*|status(?: code)?[=: ]+|\b)429\b|限流|请求过于频繁",re.I)
NETWORK=re.compile(r"timeout|timed out|connection reset|connection refused|remote.?disconnect|temporary failure|network|proxy error|连接被重置|远程主机强迫关闭|超时",re.I)
def require(test, message):
    if not test: raise RuntimeError(message)
def read_exclusions(market, file=ROOT/"tests"/"expanded_exclusion_51758953278.json"):
    data=json.loads(Path(file).read_text(encoding="utf-8"))
    require(data["run_id"]==51758953278 and data["base_candidate_sha"]==BASE,"Wrong exclusion provenance")
    item=data[market]; raw=item["symbols"]
    n=110 if market=="US" else 100
    require(len(raw)==len(set(raw))==n,"Incomplete/duplicate historical exclusions")
    return set(raw),{"run_id":data["run_id"],"historic_run_head_sha":data["historic_run_head_sha"],**{k:v for k,v in item.items() if k!="symbols"}}
def current_board(symbol):
    if not re.fullmatch(r"[0-9]{6}",symbol): return None
    n=int(symbol)
    if symbol.startswith(("600","601","603","605")): return "SH_MAIN"
    if symbol.startswith("688"): return "STAR"
    if 1<=n<=4999 and not 1001<=n<=1199: return "SZ_MAIN"
    if 300000<=n<=309799:return "GEM"
    if symbol.startswith("92"): return "BJ_92"
    return None
def hashed_order(symbols,market,stratum):
    return sorted(set(symbols),key=lambda s:(hashlib.sha256(f"{SEED}|{market}|{stratum}|{s}".encode()).digest(),s))
def deterministic_sample(population,market,history,benchmark=False):
    universe=sorted(set(population))
    require(len(universe)>=SIZE,"Insufficient directory")
    if market=="US":
        rebuilt=set(universe[:110]); allowed=set(universe)-history-rebuilt
        chosen=hashed_order(allowed,market,"all")[:SIZE]
        composition={"all":len(chosen)}
    elif benchmark:
        sh=sorted(s for s in universe if current_board(s) in ("SH_MAIN","STAR"))
        sz=sorted(s for s in universe if current_board(s) in ("SZ_MAIN","GEM"))
        require(len(sh)>=50 and len(sz)>=50,"CSI 300 lacks reconstructed 50 SH / 50 SZ reference")
        rebuilt=set(sh[:50]+sz[:50]); exclude=history|rebuilt
        left=hashed_order(set(sh)-exclude,market,"benchmark-SH")[:50]
        right=hashed_order(set(sz)-exclude,market,"benchmark-SZ")[:50]
        require(len(left)==50 and len(right)==50,"Insufficient new benchmark constituents after exclusions")
        chosen=left+right;composition={"SH":len(left),"SZ":len(right)}
    else:
        # Exact candidate first 100 ordering, not a K-line-coverage filter.
        rebuilt=set(universe[:100]); exclude=history|rebuilt
        counts=Counter(current_board(s) for s in universe)
        require(len(universe)>=4000 and all(counts[b]>=n for b,n in BOARD_MINIMUM.items()),
                f"Incomplete CN board sanity: {dict(counts)}; thresholds={BOARD_MINIMUM}")
        chosen=[];composition={}
        for b,n in BOARD_QUOTA.items():
            v=hashed_order((s for s in universe if current_board(s)==b and s not in exclude),market,b)[:n]
            require(len(v)==n,f"Not enough new listings for {b}")
            chosen.extend(v);composition[b]=len(v)
    chosen=sorted(chosen)  # updater uses SQL ORDER BY; all fixed before any quotes
    require(len(chosen)==len(set(chosen))==SIZE,"Not exactly 100 distinct preselected symbols")
    require(not(set(chosen)&(history|rebuilt)),"Historical or current-original overlap")
    return chosen,{"composition":composition,"population":len(universe),
                  "historical_exclusions":len(history),"current_reconstructed_exclusions":len(rebuilt),
                  "historical_overlap":0,"current_reconstructed_overlap":0,
                  "selected_sha256":hashlib.sha256(("\n".join(chosen)+"\n").encode()).hexdigest()}
def register(db,market,selected,names=None):
    con=connect(db)
    try:
        con.executemany("INSERT INTO symbol_master(market,symbol,company_name,currency,active) VALUES(?,?,?,?,1)",
          [(market,s,(names or {}).get(s),"CNY" if market=="CN" else "USD") for s in selected])
        con.commit()
    finally: con.close()
def cn_benchmark():
    # The previous CN historical test had no full-market universe: CSI 300 only.
    # One request; no provider retry loop. Keep scope distinct.
    import akshare as ak
    frame=ak.index_stock_cons_weight_csindex(symbol="000300")
    require(frame is not None and not frame.empty,"CSI 300 constituent list unavailable")
    names={}
    for code,name in zip(frame["成分券代码"],frame["成分券名称"]):
        code=str(code).strip()
        if re.fullmatch(r"[0-9]{1,6}",code): code=code.zfill(6)
        if current_board(code) is not None:names[code]=str(name)
    require(len(names)>=250,f"CSI 300 listing unexpectedly short: {len(names)}")
    date=str(frame["日期"].astype(str).max()) if "日期" in frame else None
    return names,date
def prepare(directory,market,report):
    history,provenance=read_exclusions(market);report["historical_provenance"]=provenance
    source_db=str(directory/"directory.sqlite")
    try:
        discovery=discover_and_register_symbols(source_db,market)
        symbols=[s for m,s,_ in _symbols(source_db) if m==market]
        chosen,info=deterministic_sample(symbols,market,history)
        report["scope"]="US_exchange_directory_sample" if market=="US" else "CN_directory_board_sanity_sample_not_full_market"
        report["directory_source"]=discovery.get("source")
        report["directory_metadata"]={"registered":discovery.get("registered_total")}
        if market=="CN":report["directory_metadata"]["board_counts"]=dict(Counter(current_board(s) for s in symbols))
        with connect(source_db) as con:
            names=dict(con.execute("SELECT symbol,company_name FROM symbol_master WHERE market=?",(market,)))
    except Exception as exc:
        report["directory_failure"]=f"{type(exc).__name__}: {exc}"
        if market!="CN":raise
        names,listing_date=cn_benchmark()
        chosen,info=deterministic_sample(names,market,history,benchmark=True)
        report["scope"]="CN_CSI300_benchmark_only_not_full_market"
        report["directory_source"]="CSI 300 (000300) constituents via AKShare"
        report["benchmark_list_date"]=listing_date
        report["directory_metadata"]={"registered":len(names),"note":"No current full-market first100 could be reconstructed; exact prior actual CN benchmark100 and today's benchmark50+50 are excluded."}
    report["sampling"]={"seed":SEED,"market":market,"selection":"sha256 deterministic ranking with fixed quotas before K-lines; no substitutions",**info}
    report["selected"]=chosen
    db=str(directory/"market.sqlite")
    register(db,market,chosen,names)
    require([s for m,s,_ in _symbols(db) if m==market]==chosen,"Quote DB differs from fixed sample")
    return db,chosen
def error_for_symbol(errors,market,symbol):
    prefix=f"{market}:{symbol}"
    return [e for e in errors if e.startswith(prefix) and (len(e)==len(prefix) or e[len(prefix)] in " :：")]
def update_batches(db,market,selected,report,checkpoint):
    report["batches"]=[]; report["attempted"]=[]; report["possibly_attempted"]=[]; report["all_errors"]=[]
    totals={k:0 for k in ("symbols","updated_symbols","rows_inserted","rows_replaced","retried_symbols","failed_symbols")}
    report["update"]=totals
    consecutive_rate=0; consecutive_network_empty=0
    for offset in range(0,len(selected),BATCH):
        subset=selected[offset:offset+BATCH]
        batch={"offset":offset,"selected":subset,"status":"in_progress"};report["batches"].append(batch)
        report["possibly_attempted"]=subset
        checkpoint()
        try:
            # Candidate desktop updater handles its own per-symbol retries / 2s pause.
            result=update_existing_symbols(db,market_filter=market,max_symbols=len(subset),symbol_offset=offset,pause_seconds=2.0)
        except Exception as exc:
            batch["status"]="aborted_unknown_partial";batch["error"]=f"{type(exc).__name__}: {exc}"
            report["stop_reason"]="updater batch exception; no speculative retry"
            checkpoint();break
        report["possibly_attempted"]=[]
        report["attempted"].extend(subset); errors=[str(x) for x in result.get("errors",[])]
        batch["status"]="returned";batch["result"]={k:int(result.get(k,0)) for k in totals}
        batch["errors"]=errors;report["all_errors"].extend(errors)
        for k in totals:totals[k]+=batch["result"][k]
        if result.get("symbols")!=len(subset):
            report["stop_reason"]="unexpected updater requested count";checkpoint();break
        rate=len([e for e in errors if RATE.search(e)]);network=len([e for e in errors if NETWORK.search(e)])
        batch["rate_limit_errors"]=rate;batch["network_errors"]=network
        consecutive_rate=consecutive_rate+1 if rate else 0
        consecutive_network_empty=consecutive_network_empty+1 if not result.get("updated_symbols") and len(errors)>=len(subset) else 0
        if rate>=2 or consecutive_rate>=2:
            report["stop_reason"]="persistent provider throttling; remaining sample not fetched"
        elif consecutive_network_empty>=2:
            report["stop_reason"]="persistent all-empty/failure batches; remaining sample not fetched"
        checkpoint()
        print(f"{market} attempted {len(report['attempted'])}/{SIZE}, updated {totals['updated_symbols']}; rate errors: {rate}",flush=True)
        if "stop_reason" in report:break
        if offset+BATCH<len(selected):time.sleep(2.0)
def inspect_history(db,market,selected,report):
    con=connect(db)
    try:
        rows=con.execute("SELECT symbol,COUNT(*),MIN(date),MAX(date) FROM daily_bars WHERE market=? GROUP BY symbol",(market,)).fetchall()
    finally:con.close()
    actual={str(s):(n,first,last) for s,n,first,last in rows}
    expected=set(selected)
    report["unexpected_symbols"]=sorted(set(actual)-expected)
    covered={s for s in selected if actual.get(s,(0,None,None))[0]>=MINIMUM}
    report["updated_from_db"]=sum(s in actual for s in selected)
    report["covered"]=len(covered)
    attempted=set(report["attempted"]);maybe=set(report["possibly_attempted"])
    errors=report["all_errors"];items=[]
    for s in selected:
        n,first,last=actual.get(s,(0,None,None));reason=error_for_symbol(errors,market,s)
        if s in maybe:status="unknown_partial_batch"
        elif s not in attempted:status="not_attempted"
        elif n>=MINIMUM:status="covered_with_errors" if reason else "covered"
        elif n:status="short_history"
        else:status="update_failed"
        if status=="not_attempted":reason=[report.get("stop_reason","diagnostic interrupted")]
        elif status=="unknown_partial_batch":reason=[report.get("stop_reason","batch interrupted")]
        elif not reason and n<MINIMUM:reason=["provider returned fewer than 100 valid imported daily bars" if n else "no valid daily bars imported"]
        items.append({"symbol":s,"bars":n,"first_date":first,"latest_date":last,"status":status,"reasons":reason})
    report["per_symbol"]=items
    report["missing_or_short"]=[row for row in items if row["bars"]<MINIMUM]
    report["not_attempted"]=sum(row["status"]=="not_attempted" for row in items)
    return covered
def main(argv=None):
    parser=argparse.ArgumentParser();parser.add_argument("market",choices=["CN","US"]);parser.add_argument("--report",type=Path);args=parser.parse_args(argv)
    report={"market":args.market,"diagnostic_only":True,"base_candidate_sha":BASE,"original_acceptance_gate":"unchanged—not evaluated by this diagnostic","required_symbols":SIZE,"minimum_valid_daily_bars":MINIMUM,"status":"in_progress","offline":"not_run"}
    path=args.report or Path(f"expanded-{args.market}.json")
    def checkpoint():
        tmp=path.with_suffix(path.suffix+".tmp");tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8");tmp.replace(path)
    checkpoint()
    try:
        with tempfile.TemporaryDirectory(prefix="daxia-expanded-") as tmpdir:
            directory=Path(tmpdir)
            code_regression(directory);report["identifier_regression"]="pass"
            db,selected=prepare(directory,args.market,report)
            checkpoint() # immutable fixed selection written BEFORE first price request
            update_batches(db,args.market,selected,report,checkpoint)
            covered=inspect_history(db,args.market,selected,report)
            checkpoint()
            verify_offline(db,args.market,covered,directory/"offline",report)
            clean=(len(report["attempted"])==SIZE and report["update"]["updated_symbols"]==SIZE and report["updated_from_db"]==SIZE and len(covered)==SIZE and not report["all_errors"] and not report["unexpected_symbols"] and report["offline"]=="pass" and "stop_reason" not in report)
            report["status"]="complete_clean_diagnostic" if clean else "partial_or_unqualified_diagnostic"
    except Exception as exc:
        report["status"]="diagnostic_error";report["failure"]=f"{type(exc).__name__}: {exc}"
    finally:
        checkpoint()
        text=f"{args.market} expansion ONLY: {report['status']}; scope={report.get('scope','unavailable')}; selected={len(report.get('selected',[]))}/{SIZE}; updated={report.get('updated_from_db',0)}/{SIZE}; valid 100+ daily={report.get('covered',0)}/{SIZE}; offline={report.get('offline','not_run')}; original gate unchanged."
        print(text,flush=True)
        summary=os.getenv("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary,"a",encoding="utf-8") as out:out.write("## Independent expansion diagnostic\n\n"+text+"\n")
    return 0 if report["status"]=="complete_clean_diagnostic" else 2
if __name__=="__main__":raise SystemExit(main())
