"""Expanded desktop batch contract and large synthetic SQLite coverage, not live data."""
import os,sys,tempfile
from pathlib import Path
from unittest.mock import patch
from contextlib import ExitStack
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from daxia import desktop, market_fetch as F, market_data as M
from test_market_rate_limit_resume_r4 import seed, prices, batch
from test_desktop_identity_callbacks_r4 import (buttons,trees,messages,variables,
    Root,Var,Widget,Tree,Button,Style,InlineThread,msg)

def test_large_cumulative(tmp):
    db=tmp/'large.sqlite'
    cn=[str(600000+i) for i in range(1200)]
    us=[f"TEST{i:04}" for i in range(300)]
    seed(db,"CN",cn); seed(db,"US",us)
    seen=[]
    def fake_cn(s,_):
        seen.append(("CN",s));return prices("CN",s)
    def fake_yahoo(m,s,_):
        seen.append((m,s));return prices(m,s)
    with patch.object(F,"_fetch_cn",fake_cn),patch.object(F,"_fetch_yahoo",fake_yahoo),patch.object(F.time,"sleep") as sleeps:
        r=batch(db,"CN",1000)
        assert r["updated_symbols"]==r["attempted_symbols"]==1000 and not r["errors"]
        assert len(seen)==1000 and [s for m,s in seen]==cn[:1000]
        r=batch(db,"CN",500)
        assert r["updated_symbols"]==200 and not r["errors"]
        assert [s for m,s in seen]==cn
        for _ in range(3):
            r=batch(db,"US",100)
            assert r["updated_symbols"]==100 and not r["errors"]
        assert [s for m,s in seen if m=="US"]==us
        assert F.market_data_health(str(db),"CN")["symbols_with_data"]==1200
        assert F.market_data_health(str(db),"US")["symbols_with_data"]==300
        assert len(set(seen))==1500
    print("PASS actual SQLite/production updater synthetic data: CN 1,000 in one batch + 200 next, US 3 x 100; 1,500 unique symbols, no overlap")

def test_cn_throttle(tmp):
    db=tmp/'throttle.sqlite'
    seed(db,"CN",[str(600000+i) for i in range(1000)])
    seed(db,"US",["AAA"])
    called=[]
    def throttled(s,_):
        called.append(s)
        raise RuntimeError("Eastmoney provider failed: HTTP 429; Sina fallback failed: Too Many Requests")
    with patch.object(F,"_fetch_cn",throttled),patch.object(F.time,"time",return_value=1000),patch.object(F.time,"sleep") as sleep:
        r=batch(db,"CN",1000)
        assert r["paused"] and r["paused_market"]=="CN" and r["attempted_symbols"]==1
        assert r["deferred_symbols"]==999 and r["retried_symbols"]==0 and called==["600000"]
        assert "A股行情供应商 限流" in r["message"]
        sleep.assert_not_called()
        r=batch(db,"CN",500)
        assert r["attempted_symbols"]==0 and r["paused"] and called==["600000"]
        with patch.object(F,"_fetch_yahoo",lambda m,s,_:prices(m,s)):
            assert batch(db,"US",100)["updated_symbols"]==1
    # On cooldown expiration resume the exact throttled ticker.
    good=[]
    with patch.object(F,"_fetch_cn",lambda s,_:(good.append(s) or prices("CN",s))),patch.object(F.time,"time",return_value=3700),patch.object(F.time,"sleep"):
        result=batch(db,"CN",100)
        assert result["updated_symbols"]==100 and good[0]=="600000"
    print("PASS explicit exhausted CN route throttle: 1 of 1,000 attempted, 999 deferred, cooldown persists, US independent, resume exact ticker")

def test_ui_settings(tmp):
    buttons.clear();trees.clear();messages.clear();variables.clear()
    data=tmp/"DaxiaAI";data.mkdir()
    db=data/"market_data.sqlite3"
    seed(db,"CN",["600001"]);seed(db,"US",["AAA"])
    observed=[]
    def wrap(db_path,**kw):
        # Capture selected limit through real desktop callback, but avoid network.
        observed.append((kw["market_filter"],kw["max_symbols"],kw["resume_batch"]))
        return {"message":"mock batch completed","updated_symbols":1,"errors":[]}
    with ExitStack() as x:
        x.enter_context(patch.dict(os.environ,{"LOCALAPPDATA":str(tmp)}))
        for n,v in {"Tk":Root,"StringVar":Var}.items():x.enter_context(patch.object(desktop.tk,n,v))
        for n in ("Frame","Notebook","LabelFrame","Label","Scrollbar"):x.enter_context(patch.object(desktop.ttk,n,Widget))
        for n,v in {"Treeview":Tree,"Button":Button,"Style":Style}.items():x.enter_context(patch.object(desktop.ttk,n,v))
        for n in ("showinfo","showerror"):x.enter_context(patch.object(desktop.messagebox,n,msg))
        x.enter_context(patch.object(desktop.threading,"Thread",InlineThread))
        x.enter_context(patch.object(F,"update_existing_symbols",wrap))
        desktop.main()
        buttons["更新A股行情"]();buttons["更新美股行情"]()
        assert observed==[("CN",300,True),("US",100,True)]
        with patch.object(desktop.simpledialog,"askinteger",return_value=1000) as ask:
            buttons["A股批量设置"]()
            assert ask.call_args.kwargs["maxvalue"]==1000 and ask.call_args.kwargs["initialvalue"]==300
        buttons["更新A股行情"]()
        assert observed[-1]==("CN",1000,True)
        assert F._market_update_state(str(db),"batch-size:CN")=="1000"
        with patch.object(desktop.simpledialog,"askinteger",return_value=500):
            buttons["美股批量设置"]()
        buttons["更新美股行情"]()
        assert observed[-1]==("US",100,True)
        assert any(title=="批量设置无效" for title,_ in messages)
        with patch.object(desktop.simpledialog,"askinteger",return_value=50):
            buttons["美股批量设置"]()
        buttons["更新美股行情"]()
        assert observed[-1]==("US",50,True)
        # Cancelled settings do not change last selection.
        with patch.object(desktop.simpledialog,"askinteger",return_value=None):
            buttons["A股批量设置"]()
        # Recreate workspace to demonstrate persisted settings.
        buttons.clear();trees.clear();messages.clear();variables.clear()
        desktop.main()
        buttons["更新A股行情"]();buttons["更新美股行情"]()
        assert observed[-2:]==[("CN",1000,True),("US",50,True)]
        assert any("本批设置上限 1000 只" in text for _,text in messages)
    print("PASS production desktop button callbacks: CN default300/select1000, US max100/select50, invalid/cancel/persist, no native GUI")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as d:
        tmp=Path(d)
        test_large_cumulative(tmp)
        test_cn_throttle(tmp)
        test_ui_settings(tmp)
    print("PASS expanded batch suite (synthetic only)")
