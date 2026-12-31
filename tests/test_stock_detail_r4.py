"""R4 detail review: synthetic fixtures, local read-only and native Windows optional."""
import hashlib,json,sqlite3,sys,tempfile
from pathlib import Path
from contextlib import closing
from datetime import date,timedelta
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from daxia import market_data,observer,alerts,stock_detail as S
import pandas as pd

def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def data(temp):
    db=temp/"market.sqlite3"; pool=temp/"pool.sqlite3"; events=temp/"events.sqlite3"
    with closing(market_data.connect(db)) as c:
        for m,s,n in [("CN","000011","合成测试A"),("CN","000059","冲突测试"),("CN","59","短码原档"),("US","TEST","合成美股")]:
            c.execute("INSERT INTO symbol_master(market,symbol,company_name) VALUES(?,?,?)",(m,s,n))
        def row(m,s,d,p,adj,cur):
            return (m,s,d,p,p+2,p-2,p+1,1000,100000,cur,adj,"synthetic")
        for i in range(75):
            d=(date(2026,1,1)+timedelta(days=i)).isoformat()
            c.execute("INSERT INTO daily_bars VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",row("CN","000011",d,10+i/10,"none" if i<5 else "qfq","CNY"))
        c.execute("INSERT INTO daily_bars VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",row("CN","000059","2026-01-01",10,"qfq","CNY"))
        c.execute("INSERT INTO daily_bars VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",row("CN","59","2026-01-02",10,"qfq","CNY"))
        c.execute("INSERT INTO daily_bars VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",row("US","TEST","2026-01-01",25,"none","USD"))
        c.commit()
    with closing(observer.connect(pool)) as c:
        c.execute("INSERT INTO stock_tracking(market,symbol,first_seen,last_seen,current_status,score,fundamental_pass,liquidity_pass,quarterly_pass,weekly_setup,weekly_buy,last_close,currency,reason) VALUES('CN','000011','2026-03-16','2026-03-16','WATCH',50,0,1,0,1,0,18,'CNY','weekly_buy_pass')")
        c.commit()
    with closing(alerts.connect_alerts(events)):pass
    snap=dict(market="CN",symbol="000011",asof="2026-03-16",score=50,fundamental_pass=False,liquidity_pass=True,quarterly_proxy_pass=False,weekly_dual_setup=True,weekly_buy_pass=False,weekly_sk=15.2,weekly_dk=14.1,weekly_lwr2=90.1,weekly_dual_distance=5.3,average_turnover_20d=25000000,minimum_turnover=20000000,turnover_quality="provider_reported")
    cfg=json.loads((Path(__file__).resolve().parents[1]/"config.json").read_text(encoding="utf-8"))
    return db,pool,events,snap,cfg

def main(native=False):
    with tempfile.TemporaryDirectory() as td:
        temp=Path(td); db,pool,events,snap,cfg=data(temp)
        before=[digest(p) for p in (db,pool,events)]
        x=S.read_chart(db,"CN","000011");assert len(x["bars"])==70 and x["omitted"]==5 and x["adjustment"]=="qfq"
        assert x["name"]=="合成测试A" and x["sources"]==["synthetic"]
        for period in S.PERIODS.values():
            bars=S.aggregate(x["bars"],period); assert sum(b["count"] for b in bars)==70
            assert bars[0]["open"]==x["bars"][0]["open"] and bars[-1]["close"]==x["bars"][-1]["close"]
            assert max(b["high"] for b in bars)==max(b["high"] for b in x["bars"])
            assert min(b["low"] for b in bars)==min(b["low"] for b in x["bars"])
        assert not S.read_chart(db,"CN","000059")["bars"] # disjoint short-code collision
        assert S.read_chart(db,"US","TEST")["bars"][0]["close"]==26
        assert not S.read_chart(db,"US","UNFOUND")["bars"]
        missing=temp/"missing.sqlite3";assert not S.read_chart(missing,"CN","000011")["bars"] and not missing.exists()
        try:S.normalize_key("CN","59");raise AssertionError("short code accepted")
        except ValueError:pass
        recent=S.capture_candidates(pd.DataFrame([snap]),cfg,"CN")
        record,details,evidence,rules=S.read_selection(pool,events,"CN","000011",recent)
        assert details["weekly_sk"]==15.2 and "当前会话" in evidence
        a=S.explain(record,details,evidence,rules,"CN")
        for expected in ("观察候选","周线低位","实际SK 15.2","实际LWR2 90.1","实际 5.3","未通过：周线低位对吻","weekly_buy_pass","不由SK>DK猜测","不能当作本次命中"):
            assert expected in a,expected
        record,details,evidence,_=S.read_selection(pool,events,"CN","000011",{})
        assert not details and "原始数值未保留" in evidence
        assert "未保存/未计算" in S.explain(record,details,evidence,S.reference_rules(cfg,"CN"),"CN")
        assert not S.read_selection(pool,events,"US","TEST",{})[0]
        assert [digest(p) for p in (db,pool,events)]==before
        with closing(sqlite3.connect(db)) as c:
            c.execute("CREATE TABLE r4_migration_metadata(key TEXT,value TEXT)")
            c.execute("INSERT INTO r4_migration_metadata VALUES('scope','AUDIT_ONLY')");c.commit()
        assert not S.read_chart(db,"CN","000011")["bars"]
        # Remove the synthetic marker only in this test fixture for native UI check.
        with closing(sqlite3.connect(db)) as c:
            c.execute("DROP TABLE r4_migration_metadata"); c.commit()
        before=[digest(p) for p in (db,pool,events)]
        if native:
            import tkinter as tk
            root=tk.Tk();root.withdraw()
            try:
                win=S.StockDetailWindow(root,db,pool,events,cfg,"CN","000011",recent);root.update()
                assert win.canvas.find_all()
                for period in S.PERIODS:
                    win.period.set(period);win.draw();root.update();assert win.bars and win.canvas.find_all()
                win.hover(SimpleNamespace(x=win.left+win.step*.5))
                assert "开" in win.fact.get() and "收" in win.fact.get()
                win.window.destroy()
                missingwin=S.StockDetailWindow(root,db,pool,events,cfg,"US","UNFOUND",recent);root.update()
                assert not missingwin.bars and missingwin.canvas.find_all();missingwin.window.destroy()
                print("PASS native Tk: five periods, hover, empty case (synthetic only)")
            finally:root.destroy()
        assert [digest(p) for p in (db,pool,events)]==before
        print("PASS stock_detail: 5 periods, exact market/code, read-only unchanged SHA, disjoint aliases, AUDIT_ONLY, fresh vs missing evidence, actual flag/rule explanation (synthetic only)")
def desktop_entry():
    from contextlib import ExitStack
    from unittest.mock import patch
    from daxia import desktop
    import shutil,os
    import test_desktop_identity_callbacks_r4 as W
    class DetailTree(W.Tree):
        def bind(self,name,cb): self.callback=cb
        def selection(self):return tuple(self.values)[:1] if getattr(self,"choose",True) else ()
        def item(self,iid,field):return self.values[iid]
        def identify_row(self,y):return next(iter(self.values),"")
        def identify_region(self,x,y):return "heading" if y==0 else "cell"
    class Window:
        def winfo_exists(self): return True
        def destroy(self): pass
    calls=[]
    class Detail:
        def __init__(self,root,db,pool,alerts,cfg,m,s,recent=None):
            calls.append((m,s));self.window=Window()
    W.buttons.clear();W.trees.clear();W.messages.clear();W.variables.clear()
    with tempfile.TemporaryDirectory() as td:
        temp=Path(td);db,pool,events,snap,cfg=data(temp)
        target=temp/"DaxiaAI";target.mkdir()
        for p,name in ((db,"market_data.sqlite3"),(pool,"observation_pool.sqlite3"),(events,"alerts.sqlite3")):shutil.copyfile(p,target/name)
        with ExitStack() as x:
            x.enter_context(patch.dict(os.environ,{"LOCALAPPDATA":td}))
            for n,v in {"Tk":W.Root,"StringVar":W.Var}.items():x.enter_context(patch.object(desktop.tk,n,v))
            for n in ("Frame","Notebook","LabelFrame","Label","Scrollbar"):x.enter_context(patch.object(desktop.ttk,n,W.Widget))
            for n,v in {"Treeview":DetailTree,"Button":W.Button,"Style":W.Style}.items():x.enter_context(patch.object(desktop.ttk,n,v))
            x.enter_context(patch.object(desktop.messagebox,"showinfo",W.msg));x.enter_context(patch.object(desktop.messagebox,"showerror",W.msg))
            x.enter_context(patch.object(desktop.simpledialog,"askstring",lambda *a,**k:"TEST"))
            x.enter_context(patch.object(S,"StockDetailWindow",Detail))
            desktop.main()
            cn,us=W.trees[:2]
            assert len(cn.values)==1 and next(iter(cn.values.values()))[1]=="000011"
            cn.callback(SimpleNamespace(x=1,y=0));assert not calls
            cn.callback(SimpleNamespace(x=1,y=12));assert calls==[("CN","000011")]
            W.buttons["查看单股K线 / 入选依据"]();assert calls[-1]==("US","TEST")
    print("PASS desktop actual new callback: header ignored, A-share double-click exact key, US manual query")
if __name__=="__main__":
    main("--native" in sys.argv);desktop_entry()

