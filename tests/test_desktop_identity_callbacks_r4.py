"""Drive desktop.main and real nested update/export callbacks with tkinter widget doubles.
No native display, Windows device or network used; data are synthetic."""
import sys, tempfile, os, sqlite3
from pathlib import Path
from unittest.mock import patch
from contextlib import ExitStack
import pandas as pd
base=Path(__file__).resolve().parents[1];mode="new";sys.path.insert(0,str(base))
from daxia import desktop, market_data as M, observer as O, market_fetch as F
buttons={}; trees=[]; messages=[]; variables=[]
class Widget:
    def __init__(self,*args,**kwargs):self.kw=kwargs
    def __getattr__(self,name):return lambda *a,**k:None
class Root(Widget):
    def after(self,ms,fn,*args):fn(*args)
class Tree(Widget):
    def __init__(self,*args,**kwargs):super().__init__(*args,**kwargs); self.values={};self.headings={};trees.append(self);self.seq=0
    def get_children(self):return list(self.values)
    def delete(self,item):self.values.pop(item,None)
    def insert(self,parent,where,values):self.seq+=1;self.values[self.seq]=tuple(values)
    def heading(self,col,**kw):self.headings[col]=kw.get("text")
class Button(Widget):
    def __init__(self,*args,**kw):super().__init__(*args,**kw);buttons[kw.get("text")]=kw["command"]
class Var:
    def __init__(self,value=""):self.value=value;variables.append(self)
    def set(self,v):self.value=v
    def get(self):return self.value
class Style(Widget):
    def theme_names(self):return ["clam"]
class InlineThread:
    def __init__(self,target,**kwargs):self.target=target
    def start(self):self.target()
def msg(title,text):messages.append((title,text))
def row(symbol,price):
    return dict(market="CN",symbol=symbol,date="2026-06-30",open=price,high=price+1,low=price-1,close=price,volume=1000,currency="CNY")
def test_desktop_identity_callbacks_r4():
    buttons.clear();trees.clear();messages.clear();variables.clear()
    with tempfile.TemporaryDirectory() as temp:
        data=Path(temp)/"DaxiaAI";data.mkdir();db=data/"market_data.sqlite3"
        c=M.connect(db)
        for s,price,name in [("59",20,"untrusted"),("000059",30,"fixture exact 000059"),("000011",10,"fixture exact 000011")]:
            c.execute("INSERT INTO symbol_master(market,symbol,company_name,active) VALUES('CN',?,?,1)",(s,name))
            c.execute("INSERT INTO daily_bars(market,symbol,date,open,high,low,close,volume,currency) VALUES(?,?,?,?,?,?,?,?,?)",tuple(row(s,price)[k] for k in ("market","symbol","date","open","high","low","close","volume","currency")))
        c.commit();c.close()
        pc=O.connect(data/"observation_pool.sqlite3")
        for s in ("59","000059","000011"):
            pc.execute("INSERT INTO stock_tracking(market,symbol,first_seen,last_seen,current_status,score,last_close) VALUES('CN',?,'2026-06-30','2026-06-30','TECHNICAL_SIGNAL',90,20)",(s,))
        pc.commit();pc.close()
        requests=[]
        def fake(symbol,start):
            requests.append(symbol);return pd.DataFrame([row(symbol,10)])
        with ExitStack() as x:
            x.enter_context(patch.dict(os.environ,{"LOCALAPPDATA":temp}))
            for n,v in {"Tk":Root,"StringVar":Var}.items():x.enter_context(patch.object(desktop.tk,n,v))
            for n in ("Frame","Notebook","LabelFrame","Label","Scrollbar"):
                x.enter_context(patch.object(desktop.ttk,n,Widget))
            for n,v in {"Treeview":Tree,"Button":Button,"Style":Style}.items():x.enter_context(patch.object(desktop.ttk,n,v))
            x.enter_context(patch.object(desktop.messagebox,"showinfo",msg));x.enter_context(patch.object(desktop.messagebox,"showerror",msg))
            x.enter_context(patch.object(desktop.threading,"Thread",InlineThread))
            x.enter_context(patch.object(F,"_fetch_cn",fake));x.enter_context(patch.object(F.time,"sleep",lambda _:None))
            desktop.main()
            cn=trees[0]; syms=[v[1] for v in cn.values.values()]
            print("DISPLAY",cn.headings,"ROWS",list(cn.values.values()))
            if mode=="new":
                assert syms==["000011"]
                assert cn.headings["company_name"]=="股票名称" and next(iter(cn.values.values()))[2]=="fixture exact 000011"
                assert any("异常历史隔离 2 条" in v.value for v in variables)
            else:
                assert set(syms)=={"59","000059","000011"}
                assert "company_name" not in cn.headings
            buttons["更新A股行情"]()
            print("UPDATE_REQUESTS",requests)
            pop=[text for title,text in messages if title=="市场行情更新完成"][-1]
            print("MODAL",repr(pop))
            if mode=="new":
                assert requests==["000011"]
                assert "\\n" not in pop and "\n\n" in pop
                assert "代码冲突/非6位隔离 2 只" in pop
                buttons["导出观察档案"]()
                valid=pd.read_csv(data/"exports"/"observation_pool.csv",dtype=str)
                assert valid.symbol.tolist()==["000011"]
                bad=pd.read_csv(data/"exports"/"identity_quarantine_ARCHIVE_ONLY.csv",dtype=str)
                assert set(bad.symbol)=={"59","000059"}
            else:
                assert set(requests)=={"59","000059","000011"}
                assert "\\n" in pop
    print("PASS",mode,"desktop.main+actual update/export callbacks with widget doubles; not native GUI")

if __name__=="__main__":
    test_desktop_identity_callbacks_r4()
