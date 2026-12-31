import datetime as d, json, os, pathlib, sqlite3, tempfile, unittest, uuid
from unittest.mock import patch
import adapter as a

class Candidate(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=pathlib.Path(self.tmp.name); self.now=1798704000
        self.env=patch.dict(os.environ,{"MASSIVE_API_KEY":"fake-massive-secret-123","APCA_API_KEY_ID":"fake-alpaca-id-123","APCA_API_SECRET_KEY":"fake-alpaca-secret-123"});self.env.start();self.addCleanup(self.env.stop)
    def approval(self,provider="massive",feed="massive_eod",**changes):
        e=self.root/"evidence.txt";e.write_text("SYNTHETIC permission fixture; no real authorization")
        obj=dict(base=a.BASE,provider=provider,feed=feed,plan="Basic",purpose="PERSONAL_RESEARCH",actual_account_permission_verified=True,user_approved_one_request=True,free_only=True,storage_authorized=True,account_type="synthetic_fixture",permission_evidence_file=e.name,permission_evidence_sha256=a.sha(e.read_bytes()),sip_entitlement_verified=True,**{})
        obj.update(changes); p=self.root/"approval.json";p.write_text(json.dumps(obj));return p
    def req(self,p="massive",s=["AAPL"],feed=None):
        return a.plan(p,feed,s)[0]
    def archive(self):return self.root/"AUDIT_ONLY-us-adapter-r2-test"
    def runreq(self,r=None,ap=None,body=None,status=200,headers={},send=None):
        r=r or self.req(); ap=ap or self.approval()
        body=body if body is not None else self.body()
        ap=self.bind_approval(ap,r)
        return a.run_one(r,ap,self.archive(),clock=lambda:self.now,send=send or (lambda x,h:(status,headers,body)))
    def bind_approval(self,template,req,**changes):
        obj=json.loads(template.read_bytes()); nonce=uuid.uuid4().hex
        obj.update(request_sha256=a.sha(a.canonical(req)),archive_sha256=a.archive_binding(self.archive()),approval_id=nonce,issued_utc=a.utc(self.now-1),expires_utc=a.utc(self.now+600))
        obj.update(changes); p=self.root/('approval-'+nonce+'.json');p.write_text(json.dumps(obj));return p
    @staticmethod
    def body(t="AAPL",**kwargs):
        row=dict(t=1797829200000,o=10,h=12,l=9,c=11,v=100)
        row.update(kwargs)
        # Dec21 midnight NY, actual synthetic timestamp set here.
        row["t"]=kwargs.get("t",int(d.datetime(2026,12,21,5,tzinfo=d.timezone.utc).timestamp()*1000))
        return json.dumps({"ticker":t,"status":"OK","adjusted":False,"results":[row]}).encode()
    def test_01_default_massive_20(self):
        p=a.plan("massive");self.assertEqual(len(p),20);self.assertEqual([v["symbols"][0] for v in p],a.SAMPLE);self.assertTrue(all(v["query"]["adjusted"]=="false" for v in p))
    def test_02_alpaca_batch_20(self):
        p=a.plan("alpaca","iex");self.assertEqual(len(p),1);self.assertEqual(p[0]["symbols"],a.SAMPLE);self.assertEqual(p[0]["scope"],"IEX_ONLY_NOT_FULL_MARKET")
    def test_03_no_implicit_feed(self):
        with self.assertRaises(ValueError):a.plan("alpaca")
    def test_04_symbol_injection(self):
        with self.assertRaises(ValueError):a.plan("massive",symbols=["x?key=bad"])
    def test_05_adjustment(self):
        self.assertEqual(a.plan("massive",adjustment="split")[0]["query"]["adjusted"],"true")
        with self.assertRaises(ValueError):a.plan("massive",adjustment="all")
    def test_06_window_limit(self):
        with self.assertRaises(ValueError):a.plan("massive",start="2020-01-01")
    def test_07_no_approval(self):
        with self.assertRaises(ValueError):self.runreq(ap=self.approval(actual_account_permission_verified=False))
        self.assertFalse(self.archive().exists())
    def test_08_company_massive_denied(self):
        with self.assertRaises(ValueError):self.runreq(ap=self.approval(purpose="COMPANY_INTERNAL_EVALUATION"))
    def test_09_paid_denied(self):
        with self.assertRaises(ValueError):self.runreq(ap=self.approval(free_only=False))
    def test_10_evidence_digest(self):
        with self.assertRaises(ValueError):self.runreq(ap=self.approval(permission_evidence_sha256="0"*64))
    def test_11_paper_sip_denied(self):
        r=self.req("alpaca",feed="sip")
        with self.assertRaises(ValueError):self.runreq(r,ap=self.approval("alpaca","sip",account_type="paper_only"))
    def test_12_creds_missing(self):
        with patch.dict(os.environ,{"MASSIVE_API_KEY":""}):
            with self.assertRaises(ValueError):self.runreq()
    def test_13_host_injection(self):
        r=self.req();r["path"]="https://evil.invalid"
        with self.assertRaises(ValueError):self.runreq(r)
    def test_14_200_raw_hash_observation(self):
        b=self.body(); result=self.runreq(body=b)
        self.assertEqual(result["state"],"OK");self.assertEqual(result["body_sha256"],a.sha(b))
        with sqlite3.connect(self.archive()/"candidate.sqlite3") as c:
            raw, rows=c.execute("SELECT body,rows_json FROM requests").fetchone()
            self.assertEqual(raw,b); x=json.loads(rows)[0];self.assertIsNone(x["published_utc"]);self.assertEqual(x["session_date"],"2026-12-21")
    def test_15_no_repeat_and_cooldown(self):
        ap=self.approval();self.runreq(ap=ap)
        with self.assertRaises(ValueError):self.runreq(self.req(s=["MSFT"]),ap=ap)
        self.now+=22
        with self.assertRaises(ValueError):self.runreq(ap=ap)
        self.assertEqual(self.runreq(self.req(s=["MSFT"]),ap=ap,body=self.body("MSFT"))["state"],"OK")
    def test_16_401_hard_stop(self):
        ap=self.approval();self.assertEqual(self.runreq(ap=ap,status=401,body=b"no authorization")["state"],"HTTP_REJECTED")
        self.now+=50000
        with self.assertRaises(ValueError):self.runreq(self.req(s=["MSFT"]),ap=ap)
    def test_17_403_hard_stop(self):
        ap=self.approval();self.runreq(ap=ap,status=403)
        self.now+=999999
        with self.assertRaises(ValueError):self.runreq(self.req(s=["MSFT"]),ap=ap)
    def test_18_429_cooldown(self):
        ap=self.approval();self.runreq(ap=ap,status=429,headers={"Retry-After":"5000"})
        self.now+=3000
        with self.assertRaises(ValueError):self.runreq(self.req(s=["MSFT"]),ap=ap)
        self.now+=2001
        self.assertEqual(self.runreq(self.req(s=["MSFT"]),ap=ap,body=self.body("MSFT"))["state"],"OK")
    def test_19_crash_uncertain_hard_stop(self):
        def crash(r,h):raise RuntimeError("secret")
        ap=self.approval();self.assertEqual(self.runreq(ap=ap,send=crash)["state"],"IN_FLIGHT_UNCERTAIN_HARD_STOP")
        self.now+=999999
        with self.assertRaises(ValueError):self.runreq(self.req(s=["MSFT"]),ap=ap)
    def test_20_secret_echo(self):
        result=self.runreq(body=b"fake-massive-secret-123")
        self.assertEqual(result["state"],"IN_FLIGHT_UNCERTAIN_HARD_STOP")
        self.assertNotIn(b"fake-massive-secret-123",(self.archive()/"candidate.sqlite3").read_bytes())
    def test_21_bad_ohlc(self):
        self.assertEqual(self.runreq(body=self.body(h=1))["state"],"INVALID_PAYLOAD")
    def test_22_wrong_ticker(self):
        self.assertEqual(self.runreq(body=self.body("MSFT"))["state"],"INVALID_PAYLOAD")
    def test_23_empty_not_suspension(self):
        self.assertEqual(self.runreq(body=b'{"ticker":"AAPL","status":"OK","adjusted":false,"results":[]}')["state"],"EMPTY_UNVERIFIED")
    def test_24_false_success(self):
        self.assertEqual(self.runreq(body=b'{"ticker":"AAPL","status":"ERROR","results":[]}')["state"],"INVALID_PAYLOAD")
    def test_25_massive_no_next_url(self):
        b=json.loads(self.body());b["next_url"]="https://evil.invalid"
        self.assertEqual(self.runreq(body=json.dumps(b).encode())["state"],"INVALID_PAYLOAD")
    def test_26_alpaca_pagination(self):
        r=self.req("alpaca",feed="iex"); ap=self.approval("alpaca","iex")
        o={"bars":{"AAPL":[dict(t="2026-12-21T05:00:00Z",o=10,h=12,l=9,c=11,v=1)]},"next_page_token":"opaque"}
        result=self.runreq(r,ap,body=json.dumps(o).encode());self.assertEqual(result["state"],"OK")
        nxt=result["next"];self.now+=13;o.pop("next_page_token");o["bars"]["AAPL"][0]["t"]="2026-12-22T05:00:00Z"
        self.assertEqual(self.runreq(nxt,ap,body=json.dumps(o).encode())["state"],"OK")
    def test_27_unbound_token(self):
        r=self.req("alpaca",feed="iex");r["query"]["page_token"]="bad"
        with self.assertRaises(ValueError):self.runreq(r,self.approval("alpaca","iex"))
    def test_28_cross_provider_isolation(self):
        self.runreq();self.now+=999
        with self.assertRaises(ValueError):self.runreq(self.req("alpaca",feed="iex"),self.approval("alpaca","iex"))
    def test_29_old_db_refusal(self):
        self.archive().mkdir();(self.archive()/"old.db").write_bytes(b"do not touch")
        with self.assertRaises(ValueError):self.runreq()
        self.assertEqual((self.archive()/"old.db").read_bytes(),b"do not touch")
    def test_30_immutable(self):
        self.runreq()
        with sqlite3.connect(self.archive()/"candidate.sqlite3") as c:
            with self.assertRaises(sqlite3.DatabaseError):c.execute("DELETE FROM requests")
            with self.assertRaises(sqlite3.DatabaseError):c.execute("UPDATE requests SET state='X'")
    def test_31_discrepancies_no_merge(self):
        row=a.normalize(self.req(),json.loads(self.body()),"obs")[0]
        other=dict(row,feed="iex",provider="alpaca",scope="IEX_ONLY_NOT_FULL_MARKET",v=1)
        self.assertEqual(a.discrepancies([row],[other])[0]["status"],"CROSS_FEED_SESSION_UNQUALIFIED_DIAGNOSTIC_ONLY")
        self.assertFalse(a.discrepancies([row],[other])[0]["merge_allowed"])
    def test_32_future_date_reject(self):
        t=int(d.datetime(2027,1,1,5,tzinfo=d.timezone.utc).timestamp()*1000)
        self.assertEqual(self.runreq(body=self.body(t=t))["state"],"INVALID_PAYLOAD")

    def test_33_duplicate_pages(self):
        r=self.req("alpaca",feed="iex"); ap=self.approval("alpaca","iex")
        o={"bars":{"AAPL":[dict(t="2026-12-21T05:00:00Z",o=10,h=12,l=9,c=11,v=1)]},"next_page_token":"opaque"}
        result=self.runreq(r,ap,body=json.dumps(o).encode());self.assertEqual(result["state"],"OK");self.now+=13
        nxt=result["next"];o.pop("next_page_token")
        self.assertEqual(self.runreq(nxt,ap,body=json.dumps(o).encode())["state"],"INVALID_DUPLICATE_PAGE_ROWS")
    def test_34_no_future_request(self):
        r=a.plan("massive",symbols=["AAPL"],start="2026-12-31",end="2026-12-31")[0]
        with self.assertRaises(ValueError):self.runreq(r)
if __name__=="__main__": unittest.main(verbosity=2)
