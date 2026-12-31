"""R4 candidate ONLY: no production imports; opt-in one-request archival runner."""
from __future__ import annotations
from contextlib import closing
import argparse, datetime as dt, hashlib, json, math, os, pathlib, re, sqlite3, time, urllib.error, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

BASE="53ee62805e8380439241b1a5d31acd5ec929adc2"
SAMPLE="AAPL MSFT NVDA AMZN GOOGL JPM BAC V XOM JNJ WMT CAT NEE F CROX HIMS CALM SPY QQQ IWM".split()
EDGE="GOOG BRK.B NFLX CRCL BABA MAMA".split()
START, END="2026-12-21", "2026-12-29"
UTC=dt.timezone.utc
NY=ZoneInfo("America/New_York")
PURPOSES={"PERSONAL_RESEARCH","COMPANY_INTERNAL_EVALUATION"}
PROVIDERS={"massive":("api.massive.com",21), "alpaca":("data.alpaca.markets",12)}
SYMBOL=re.compile(r"^[A-Z][A-Z0-9.]{0,14}$")

def sha(data): return hashlib.sha256(data).hexdigest()
def canonical(obj): return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",",":"), allow_nan=False).encode()
def utc(epoch): return dt.datetime.fromtimestamp(epoch,UTC).isoformat()
def require(condition, message):
    if not condition: raise ValueError(message)

def plan(provider,feed=None,symbols=SAMPLE,start=START,end=END,adjustment="raw"):
    require(provider in PROVIDERS,"unsupported provider")
    symbols=list(symbols)
    require(symbols and len(set(symbols))==len(symbols) and all(SYMBOL.fullmatch(x) for x in symbols),"invalid symbols")
    require(0<=(dt.date.fromisoformat(end)-dt.date.fromisoformat(start)).days<=730,"invalid or unbounded window")
    require(adjustment in {"raw","split"},"only raw or split adjustment qualified as candidates")
    if provider=="massive":
        require(feed in {None,"massive_eod"},"invalid Massive feed")
        return [dict(provider=provider,feed="massive_eod",symbols=[s],start=start,end=end,adjustment=adjustment,path=f"/v2/aggs/ticker/{urllib.parse.quote(s,safe='')}/range/1/day/{start}/{end}",query={"adjusted":str(adjustment=="split").lower(),"sort":"asc","limit":"5000"},scope="EOD_PROVIDER_SESSION_VOLUME_NOT_ASSUMED_REGULAR") for s in symbols]
    require(feed in {"iex","sip"},"explicit Alpaca feed required")
    return [dict(provider=provider,feed=feed,symbols=symbols,start=start,end=end,adjustment=adjustment,path="/v2/stocks/bars",query={"symbols":",".join(symbols),"timeframe":"1Day","start":start+"T00:00:00"+dt.datetime.combine(dt.date.fromisoformat(start),dt.time(),NY).strftime("%z")[:3]+":"+dt.datetime.combine(dt.date.fromisoformat(start),dt.time(),NY).strftime("%z")[3:],"end":end+"T23:59:59"+dt.datetime.combine(dt.date.fromisoformat(end),dt.time(),NY).strftime("%z")[:3]+":"+dt.datetime.combine(dt.date.fromisoformat(end),dt.time(),NY).strftime("%z")[3:],"feed":feed,"adjustment":adjustment,"asof":"-","currency":"USD","limit":"10000","sort":"asc"},scope="IEX_ONLY_NOT_FULL_MARKET" if feed=="iex" else "SIP_PROVIDER_SESSION_VOLUME_NOT_ASSUMED_REGULAR")]

def archive_binding(path):
    """Bind approvals to one exact archive location without exposing it."""
    return sha(os.path.normcase(os.fspath(pathlib.Path(path).resolve())).encode())

def approval_time(value):
    require(isinstance(value,str),"approval UTC timestamp required")
    instant=dt.datetime.fromisoformat(value.replace("Z","+00:00"))
    require(instant.tzinfo is not None and instant.utcoffset()==dt.timedelta(0),"approval timestamps must be UTC")
    return instant.timestamp()

def approve(path,req,archive_path,now):
    """Exact request and nonce; human account authority still must be verified."""
    provider,feed=req["provider"],req["feed"]
    p=pathlib.Path(path)
    approval_bytes=p.read_bytes(); obj=json.loads(approval_bytes)
    require(obj.get("base")==BASE and obj.get("provider")==provider and obj.get("feed")==feed,"approval mismatch")
    require(obj.get("purpose") in PURPOSES and obj.get("plan")=="Basic" and obj.get("actual_account_permission_verified") is True and obj.get("user_approved_one_request") is True and obj.get("free_only") is True and obj.get("storage_authorized") is True,"actual permission and usage/storage approval required")
    if provider=="massive":
        require(obj["purpose"]=="PERSONAL_RESEARCH","Massive individual free plan not permitted for company evaluation by this candidate")
    if provider=="alpaca" and feed=="sip":
        require(obj.get("sip_entitlement_verified") is True and obj.get("account_type")!="paper_only","SIP requires separate actual entitlement; paper-only declined")
    require(isinstance(obj.get("account_type"),str) and obj["account_type"].strip(),"actual account type required")
    require(obj.get("request_sha256")==sha(canonical(req)),"approval is not bound to exact request")
    require(obj.get("archive_sha256")==archive_binding(archive_path),"approval is not bound to exact archive")
    approval_id=obj.get("approval_id")
    require(isinstance(approval_id,str) and re.fullmatch(r"[A-Za-z0-9_-]{16,128}",approval_id),"unique approval ID required")
    issued=approval_time(obj.get("issued_utc")); expiry=approval_time(obj.get("expires_utc"))
    require(math.isfinite(now) and issued<=now<expiry and 0<expiry-issued<=86400,"approval expired, future or exceeds 24-hour scope")
    require(isinstance(obj.get("permission_evidence_file"),str),"evidence file required")
    evidence=p.parent/obj["permission_evidence_file"]
    require(evidence.is_file() and sha(evidence.read_bytes())==obj.get("permission_evidence_sha256"),"permission evidence digest mismatch")
    entitlement=sha(canonical({k:obj[k] for k in ("base","provider","feed","plan","purpose","account_type","permission_evidence_sha256")}))
    return sha(approval_bytes),obj["purpose"],obj["permission_evidence_sha256"],approval_id,entitlement,issued,expiry

def creds(provider):
    names=["MASSIVE_API_KEY"] if provider=="massive" else ["APCA_API_KEY_ID","APCA_API_SECRET_KEY"]
    vals=[os.environ.get(k,"") for k in names]
    require(all(v and v.strip()==v and "\r" not in v and "\n" not in v for v in vals),"required credentials absent/invalid")
    headers={"Authorization":"Bearer "+vals[0]} if provider=="massive" else {"APCA-API-KEY-ID":vals[0],"APCA-API-SECRET-KEY":vals[1]}
    return headers,vals

def url(req):
    host=PROVIDERS[req["provider"]][0]
    return "https://"+host+req["path"]+"?"+urllib.parse.urlencode(req["query"])

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

def transport(req,headers):
    op=urllib.request.build_opener(NoRedirect())
    try:
        response=op.open(urllib.request.Request(url(req),headers=headers,method="GET"),timeout=30)
    except urllib.error.HTTPError as err: response=err
    with response:
        body=response.read(32*1024*1024+1)
        require(len(body)<=32*1024*1024,"oversize response rejected")
        return response.code, {k:response.headers.get(k) for k in ("Retry-After","X-Request-ID","Date","Content-Type") if response.headers.get(k)},body

def retry_after(headers,now):
    from email.utils import parsedate_to_datetime
    v=headers.get("Retry-After","")
    try: return max(0,int(v))
    except Exception:
        try: return max(0,parsedate_to_datetime(v).timestamp()-now)
        except Exception: return 0

def next_request(req,obj):
    if req["provider"]=="alpaca":
        token=obj.get("next_page_token")
        if not token: return None
        require(isinstance(token,str) and len(token)<=4096 and token!=req["query"].get("page_token"),"invalid/repeated page token")
        return dict(req,query={**req["query"],"page_token":token})
    # Single ticker daily windows fit one page by contract; unexpected pagination requires independent review.
    require(not obj.get("next_url"),"unexpected Massive pagination: stop, no next_url following")
    return None

def normalize(req, obj, observed):
    if req["provider"]=="massive":
        require(obj.get("status") in {"OK","DELAYED"} and obj.get("ticker")==req["symbols"][0],"Massive business success/source identity required")
        require(type(obj.get("adjusted")) is bool and obj["adjusted"]==(req["adjustment"]=="split"),"Massive adjustment metadata absent or contradicts request")
        values={req["symbols"][0]:obj.get("results",[])}
    else:
        require(isinstance(obj.get("bars"),dict),"Alpaca bars missing")
        values=obj["bars"]
    out=[]
    seen=set()
    for symbol,rows in values.items():
        require(symbol in req["symbols"] and isinstance(rows,list),"unexpected symbol or rows")
        for row in rows:
            if req["provider"]=="massive":
                raw_t=row["t"]
                require(type(raw_t) is int,"Massive integer epoch required")
                t=dt.datetime.fromtimestamp(raw_t/1000,UTC)
                day=(t+dt.timedelta(hours=3)).astimezone(NY).date().isoformat()
                date_rule="massive_day_label_plus3h_then_NY_candidate"
            else:
                raw_t=row["t"]
                t=dt.datetime.fromisoformat(raw_t.replace("Z","+00:00"))
                require(t.tzinfo is not None,"timestamp must include offset")
                day=t.astimezone(NY).date().isoformat()
                date_rule="alpaca_timestamp_NY"
            require(req["start"]<=day<=req["end"],"session date outside requested range")
            k=(symbol,day); require(k not in seen,"duplicate bar in page"); seen.add(k)
            vals={key:row[key] for key in ("o","h","l","c","v")}
            require(all(type(v) in (int,float) and math.isfinite(v) and v>=0 for v in vals.values()),"invalid finite/nonnegative OHLCV")
            require(min(vals[k] for k in "ohlc")>0 and vals["l"]<=min(vals["o"],vals["c"])<=max(vals["o"],vals["c"])<=vals["h"],"invalid OHLC")
            out.append(dict(provider=req["provider"],feed=req["feed"],adjustment=req["adjustment"],scope=req["scope"],symbol=symbol,session_date=day,raw_timestamp=raw_t,utc_timestamp=t.astimezone(UTC).isoformat(),date_rule=date_rule,observed_utc=observed,published_utc=None,availability="OBSERVED_ONLY_NOT_PIT_PROOF",currency="USD",**vals))
    return out

DDL="""CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY,request_json BLOB NOT NULL,state TEXT NOT NULL,observed_utc TEXT,status INTEGER,headers BLOB,body_sha256 TEXT,body BLOB,error TEXT,rows_json BLOB,next_json BLOB,approval_sha TEXT NOT NULL,approval_id TEXT NOT NULL UNIQUE,entitlement_sha TEXT NOT NULL,evidence_sha TEXT NOT NULL,purpose TEXT NOT NULL); CREATE TABLE IF NOT EXISTS provider_state(provider TEXT PRIMARY KEY,next_at REAL NOT NULL DEFAULT 0,blocked INTEGER NOT NULL DEFAULT 0,purpose TEXT NOT NULL,feed TEXT NOT NULL,entitlement_sha TEXT NOT NULL); CREATE TRIGGER IF NOT EXISTS archive_no_delete BEFORE DELETE ON requests BEGIN SELECT RAISE(ABORT,'archive immutable delete'); END; CREATE TRIGGER IF NOT EXISTS archive_completed_no_update BEFORE UPDATE ON requests WHEN OLD.state != 'IN_FLIGHT' BEGIN SELECT RAISE(ABORT,'archive completed immutable'); END;"""
APP_ID=0x52345542

def connect(path):
    path=pathlib.Path(path)
    require(path.name.startswith("AUDIT_ONLY-us-adapter-r2-") and not path.is_symlink(),"dedicated AUDIT_ONLY directory name required")
    path.mkdir(exist_ok=True)
    marker=path/"AUDIT_ONLY"
    db=path/"candidate.sqlite3"
    require(not marker.is_symlink() and not db.is_symlink(),"symlink rejected")
    if not marker.exists():
        require(not any(path.iterdir()),"refuse existing unrelated directory")
        marker.write_text("R4 independent US adapter candidate R2 only\n")
    require(marker.read_text()=="R4 independent US adapter candidate R2 only\n","audit marker mismatch")
    fresh=not db.exists(); con=sqlite3.connect(db,timeout=10)
    if fresh:
        con.executescript(DDL); con.execute(f"PRAGMA application_id={APP_ID}"); con.commit()
    if con.execute("PRAGMA application_id").fetchone()[0]!=APP_ID:
        con.close(); raise ValueError("not candidate schema")
    return con

def run_one(req,approval_path,archive_path,*,send=transport,clock=time.time):
    """One explicit request, durable reservation before send. No auto-retry/fallback."""
    require(req["provider"] in PROVIDERS,"unsupported")
    # Reconstruct allowable path/query to prevent malicious redirects or credential disclosure.
    allowed=plan(req["provider"],req["feed"],req["symbols"],req["start"],req["end"],req["adjustment"])[0]
    query=dict(req["query"]); token=query.pop("page_token",None)
    require({**req,"query":query}==allowed,"request differs from fixed official plan")
    if token is not None: require(req["provider"]=="alpaca" and isinstance(token,str) and 0<len(token)<=4096,"invalid page token")
    rid=sha(canonical(req)); now=clock()
    approval,purpose,evidence,approval_id,entitlement,issued,expiry=approve(approval_path,req,archive_path,now)
    headers,secrets=creds(req["provider"])
    require(dt.date.fromisoformat(req["end"])<dt.datetime.fromtimestamp(now,UTC).astimezone(NY).date(),"only completed prior session dates requested; actual publication still unverified")
    with closing(connect(archive_path)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        now=clock()
        require(issued<=now<expiry,"approval expired before reservation")
        require(not con.execute("SELECT 1 FROM provider_state WHERE provider<>?",(req["provider"],)).fetchone(),"provider must use separate archive")
        state=con.execute("SELECT next_at,blocked,purpose,feed,entitlement_sha FROM provider_state WHERE provider=?",(req["provider"],)).fetchone()
        require(not state or (now>=state[0] and not state[1] and state[2:]==(purpose,req["feed"],entitlement)),"cooldown/hard stop or stable entitlement changed; separate explicit review required")
        require(not con.execute("SELECT 1 FROM requests WHERE state='IN_FLIGHT'").fetchone(),"unresolved request; no automatic crash retry")
        require(not con.execute("SELECT 1 FROM requests WHERE id=?",(rid,)).fetchone(),"request already recorded; do not repeat automatically")
        require(not con.execute("SELECT 1 FROM requests WHERE approval_id=?",(approval_id,)).fetchone(),"approval ID already consumed; do not repeat")
        if token:
            require(con.execute("SELECT 1 FROM requests WHERE next_json=? AND state='OK' AND entitlement_sha=?",(canonical(req),entitlement)).fetchone(),"page token not bound to archived successful prior page and entitlement")
        con.execute("INSERT OR IGNORE INTO provider_state VALUES(?,?,?,?,?,?)",(req["provider"],0,0,purpose,req["feed"],entitlement))
        con.execute("UPDATE provider_state SET next_at=? WHERE provider=?",(now+PROVIDERS[req["provider"]][1],req["provider"]))
        con.execute("INSERT INTO requests(id,request_json,state,approval_sha,approval_id,entitlement_sha,evidence_sha,purpose) VALUES(?,?,'IN_FLIGHT',?,?,?,?,?)",(rid,canonical(req),approval,approval_id,entitlement,evidence,purpose))
    try:
        # Keep the durable consumed reservation and stop without sending if approval expires.
        if not issued<=clock()<expiry:
            return {"id":rid,"state":"IN_FLIGHT_APPROVAL_EXPIRED_NO_REQUEST"}
        status,resp_headers,body=send(req,headers)
        require(type(status) is int and isinstance(body,bytes),"malformed HTTP response")
        require(not any(v.encode() in body or v in str(resp_headers) for v in secrets),"response may echo secret; fail closed")
    except Exception:
        # Keep in-flight on uncertain transport outcome; don't expose exception text (could contain credentials).
        return {"id":rid,"state":"IN_FLIGHT_UNCERTAIN_HARD_STOP"}
    observed_at=clock(); observed=utc(observed_at)
    state="HTTP_REJECTED"; error=None; rows=None; nxt=None
    if status==200:
        try:
            obj=json.loads(body); rows=normalize(req,obj,observed)
            nxt=next_request(req,obj)
            if not rows: state="EMPTY_UNVERIFIED"; error="empty_not_missing_or_suspended"
            else: state="OK"
        except Exception: state="INVALID_PAYLOAD"; error="schema_or_normalization_rejected"
    elif status in (401,403): error="authorization_required_or_denied"
    elif status==429: error="rate_limited"
    else: error="unexpected_status"
    with closing(connect(archive_path)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        if state=="OK":
            keys={(x["symbol"],x["session_date"],x["adjustment"]) for x in rows}
            for old_req,old_rows in con.execute("SELECT request_json,rows_json FROM requests WHERE state='OK' AND rows_json IS NOT NULL"):
                old_req=json.loads(old_req)
                # Repeated date observations of deliberate independent windows remain separate; disallow duplicate page rows only within identical request family.
                family=lambda p:{**p,"query":{k:v for k,v in p["query"].items() if k!="page_token"}}
                if family(old_req)==family(req) and keys & {(x["symbol"],x["session_date"],x["adjustment"]) for x in json.loads(old_rows)}:
                    state="INVALID_DUPLICATE_PAGE_ROWS"; error="duplicate_symbol_session_across_pages"; nxt=None; rows=None; break
        blocked=int(state!="OK" and status!=429)
        # One archive-wide conservative default on 429, no retry of same request even after cooldown.
        delay=max(PROVIDERS[req["provider"]][1],retry_after(resp_headers,observed_at),2700 if status==429 else 0)
        con.execute("UPDATE provider_state SET next_at=?,blocked=? WHERE provider=?",(observed_at+delay,blocked,req["provider"]))
        con.execute("UPDATE requests SET state=?,observed_utc=?,status=?,headers=?,body_sha256=?,body=?,error=?,rows_json=?,next_json=? WHERE id=? AND state='IN_FLIGHT'",(state,observed,status,canonical(resp_headers),sha(body),body,error,canonical(rows) if rows is not None else None,canonical(nxt) if nxt else None,rid))
    return {"id":rid,"state":state,"http":status,"rows_count":len(rows or []),"body_sha256":sha(body),"next":nxt,"observed_utc":observed}

def discrepancies(left,right):
    """Diagnostic only. Never creates a merged OHLCV series."""
    ix=lambda rows:{(r["symbol"],r["session_date"],r["adjustment"]):r for r in rows}
    a,b=ix(left),ix(right)
    out=[]
    for k in sorted(a.keys()|b.keys()):
        l,r=a.get(k),b.get(k)
        if not l or not r:
            out.append(dict(key=k,status="MISSING_COUNTERPART_NOT_PROVEN_MISSING_MARKET_BAR")); continue
        comparable=l["provider"]==r["provider"] and l["feed"]==r["feed"] and l["scope"]==r["scope"]
        out.append(dict(key=k,status="SAME_DECLARED_CONTRACT_DIAGNOSTIC" if comparable else "CROSS_FEED_SESSION_UNQUALIFIED_DIAGNOSTIC_ONLY",left_feed=l["feed"],right_feed=r["feed"],difference={f:l[f]-r[f] for f in "ohlcv"},merge_allowed=False,availability_proven=False))
    return out

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--provider",choices=PROVIDERS,required=True); p.add_argument("--feed",choices=["massive_eod","iex","sip"])
    p.add_argument("--symbols",nargs="+",default=SAMPLE); p.add_argument("--start",default=START); p.add_argument("--end",default=END); p.add_argument("--adjustment",choices=["raw","split"],default="raw")
    p.add_argument("--execute-one",action="store_true"); p.add_argument("--index",type=int,default=0); p.add_argument("--approval"); p.add_argument("--archive")
    p.add_argument("--resume-json",help="explicit archived next request JSON, not remote URL")
    ns=p.parse_args()
    requests=plan(ns.provider,ns.feed,ns.symbols,ns.start,ns.end,ns.adjustment)
    if not ns.execute_one:
        print(json.dumps({"base":BASE,"mode":"DRY_PLAN_NO_NETWORK","requests":requests},indent=2,ensure_ascii=False)); return
    require(ns.approval and ns.archive,"actual local approval and independent archive required")
    req=json.loads(pathlib.Path(ns.resume_json).read_bytes()) if ns.resume_json else requests[ns.index]
    print(json.dumps(run_one(req,ns.approval,ns.archive),ensure_ascii=False,indent=2))

if __name__=="__main__": main()
