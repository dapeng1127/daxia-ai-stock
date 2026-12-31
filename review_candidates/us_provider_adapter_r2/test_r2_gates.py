"""Independent stronger gates, all transports synthetic; no actual HTTP or credentials."""
import datetime as dt, json, os, pathlib, sqlite3, tempfile, unittest, uuid
from unittest.mock import patch
import adapter as a
class R2Gates(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=pathlib.Path(self.temp.name);self.now=1798704000
  self.archive=self.root/'AUDIT_ONLY-us-adapter-r2-focused';self.calls=[];self.env=patch.dict(os.environ,{'MASSIVE_API_KEY':'synthetic-massive-no-network'});self.env.start();self.addCleanup(self.env.stop)
  self.ev=self.root/'authority.txt'; self.ev.write_text('SYNTHETIC NO ACTUAL ENTITLEMENT')
 def req(self,s='AAPL',adjustment='raw'):return a.plan('massive',symbols=[s],adjustment=adjustment)[0]
 def approval(self,r,**changes):
  obj=dict(base=a.BASE,provider=r['provider'],feed=r['feed'],plan='Basic',purpose='PERSONAL_RESEARCH',actual_account_permission_verified=True,user_approved_one_request=True,free_only=True,storage_authorized=True,account_type='synthetic_only',permission_evidence_file=self.ev.name,permission_evidence_sha256=a.sha(self.ev.read_bytes()),request_sha256=a.sha(a.canonical(r)),archive_sha256=a.archive_binding(self.archive),approval_id=uuid.uuid4().hex,issued_utc=a.utc(self.now-1),expires_utc=a.utc(self.now+600));obj.update(changes)
  f=self.root/(uuid.uuid4().hex+'.json');f.write_text(json.dumps(obj)); return f
 def body(self,r,flag=False,omit=False):
  row=dict(t=int(dt.datetime(2026,12,21,5,tzinfo=dt.timezone.utc).timestamp()*1000),o=10,h=11,l=9,c=10,v=1)
  obj=dict(ticker=r['symbols'][0],status='OK',results=[row]);
  if not omit:obj['adjusted']=flag
  return json.dumps(obj).encode()
 def call(self,r,approval,*,body=None,archive=None,status=200):
  b=self.body(r,flag=r['adjustment']=='split') if body is None else body
  def mock(req,headers):self.calls.append(req['symbols'][0]);return status,{},b
  return a.run_one(r,approval,archive or self.archive,send=mock,clock=lambda:self.now)
 def test_01_legacy_approval_rejected(self):
  r=self.req(); ap=self.approval(r);obj=json.loads(ap.read_text());obj.pop('request_sha256');ap.write_text(json.dumps(obj))
  with self.assertRaisesRegex(ValueError,'exact request'):self.call(r,ap)
  self.assertEqual(self.calls,[]);self.assertFalse(self.archive.exists())
 def test_02_approval_replay_to_different_symbol_rejected(self):
  r=self.req();ap=self.approval(r); self.assertEqual(self.call(r,ap)['state'],'OK');self.now+=22
  with self.assertRaisesRegex(ValueError,'exact request'):self.call(self.req('MSFT'),ap)
  self.assertEqual(self.calls,['AAPL'])
 def test_03_new_per_request_approval_same_entitlement_allowed(self):
  r=self.req(); ap=self.approval(r);self.assertEqual(self.call(r,ap)['state'],'OK');self.now+=22
  r2=self.req('MSFT'); ap2=self.approval(r2); self.assertEqual(self.call(r2,ap2)['state'],'OK');self.assertEqual(self.calls,['AAPL','MSFT'])
  with sqlite3.connect(self.archive/'candidate.sqlite3') as db:
   counts=db.execute('select count(*),count(distinct approval_id),count(distinct approval_sha),count(distinct entitlement_sha) from requests').fetchone();self.assertEqual(counts,(2,2,2,1))
 def test_04_reused_nonce_with_new_request_rejected(self):
  r=self.req();ap=self.approval(r);self.call(r,ap);nonce=json.loads(ap.read_text())['approval_id'];self.now+=22;r2=self.req('MSFT')
  with self.assertRaisesRegex(ValueError,'already consumed'):self.call(r2,self.approval(r2,approval_id=nonce))
  self.assertEqual(self.calls,['AAPL'])
 def test_05_approval_other_archive_rejected(self):
  r=self.req();ap=self.approval(r);target=self.root/'AUDIT_ONLY-us-adapter-r2-other'
  with self.assertRaisesRegex(ValueError,'exact archive'):self.call(r,ap,archive=target)
  self.assertFalse(target.exists());self.assertEqual(self.calls,[])
 def test_06_expired_approval_rejected(self):
  r=self.req()
  with self.assertRaisesRegex(ValueError,'expired'):self.call(r,self.approval(r,issued_utc=a.utc(self.now-60),expires_utc=a.utc(self.now)))
  self.assertEqual(self.calls,[])
 def test_07_future_approval_rejected(self):
  r=self.req()
  with self.assertRaisesRegex(ValueError,'expired, future'):self.call(r,self.approval(r,issued_utc=a.utc(self.now+1)))
  self.assertEqual(self.calls,[])
 def test_08_changed_entitlement_rejected(self):
  r=self.req();self.call(r,self.approval(r));self.now+=22;self.ev.write_text('OTHER SYNTHETIC ENTITLEMENT');r2=self.req('MSFT')
  with self.assertRaisesRegex(ValueError,'stable entitlement changed'):self.call(r2,self.approval(r2))
  self.assertEqual(self.calls,['AAPL'])
 def test_09_massive_wrong_adjustment_rejected_and_archived(self):
  r=self.req();bad=self.body(r,flag=True);out=self.call(r,self.approval(r),body=bad);self.assertEqual(out['state'],'INVALID_PAYLOAD');self.assertEqual(out['rows_count'],0)
  with sqlite3.connect(self.archive/'candidate.sqlite3') as db:self.assertEqual(db.execute('select body,body_sha256,rows_json from requests').fetchone(),(bad,a.sha(bad),None))
 def test_10_massive_missing_adjustment_rejected(self):
  r=self.req();self.assertEqual(self.call(r,self.approval(r),body=self.body(r,omit=True))['state'],'INVALID_PAYLOAD')
 def test_11_massive_nonbool_adjustment_rejected(self):
  r=self.req();self.assertEqual(self.call(r,self.approval(r),body=self.body(r,flag=0))['state'],'INVALID_PAYLOAD')
 def test_12_massive_split_exact_flag_accepted(self):
  r=self.req(adjustment='split');self.assertEqual(self.call(r,self.approval(r),body=self.body(r,flag=True))['state'],'OK')
  with sqlite3.connect(self.archive/'candidate.sqlite3') as db: self.assertEqual(json.loads(db.execute('select rows_json from requests').fetchone()[0])[0]['adjustment'],'split')
 def test_13_same_request_new_approval_cannot_repeat(self):
  r=self.req();self.call(r,self.approval(r));self.now+=22
  with self.assertRaisesRegex(ValueError,'request already recorded'):self.call(r,self.approval(r))
  self.assertEqual(self.calls,['AAPL'])
 def test_14_r1_marker_refused_no_change(self):
  self.archive.mkdir(); marker=self.archive/'AUDIT_ONLY'; marker.write_text('R4 independent US adapter candidate only\n'); (self.archive/'candidate.sqlite3').write_bytes(b'SYNTHETIC OLD FILE')
  old=(self.archive/'candidate.sqlite3').read_bytes();r=self.req()
  with self.assertRaisesRegex(ValueError,'marker mismatch'):self.call(r,self.approval(r))
  self.assertEqual((self.archive/'candidate.sqlite3').read_bytes(),old);self.assertEqual(self.calls,[])
 def test_15_429_new_approval_still_respects_cooldown(self):
  r=self.req();self.assertEqual(self.call(r,self.approval(r),status=429)['state'],'HTTP_REJECTED');self.now+=22;r2=self.req('MSFT')
  with self.assertRaisesRegex(ValueError,'cooldown'):self.call(r2,self.approval(r2))
  self.assertEqual(self.calls,['AAPL']);self.now+=2700;self.assertEqual(self.call(r2,self.approval(r2))['state'],'OK')
 def test_16_expiry_after_reservation_stops_transport(self):
  r=self.req(); ap=self.approval(r,expires_utc=a.utc(self.now+1)); times=iter([self.now,self.now,self.now+2]); sender=lambda *args:self.fail('Expired approval must not hit transport')
  x=a.run_one(r,ap,self.archive,send=sender,clock=lambda:next(times));self.assertEqual(x['state'],'IN_FLIGHT_APPROVAL_EXPIRED_NO_REQUEST')
  with sqlite3.connect(self.archive/'candidate.sqlite3') as db:self.assertEqual(db.execute('select state,status from requests').fetchone(),('IN_FLIGHT',None))
  self.assertEqual(self.calls,[])
if __name__=='__main__':unittest.main(verbosity=2)
