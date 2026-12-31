"""Review-only read-only chart and actual selection-evidence viewer."""
from __future__ import annotations
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
import json
import math
import re
import sqlite3
import tkinter as tk
from tkinter import ttk

from daxia.symbol_identity import valid_cn_code, valid_asof, legacy_identity_gate

PERIODS = {"日线": "D", "周线": "W", "月线": "M", "季线": "Q", "年线": "Y"}
FLAGS = {
    "liquidity_pass": "流动性",
    "weekly_setup": "周线双指标对吻准备条件",
    "weekly_buy": "周线低位对吻 + SKDJ金叉",
    "quarterly_pass": "季度代理条件（不是已确认多方炮）",
    "fundamental_pass": "基本面（当前技术版非必需）",
}
SOURCE_FLAGS = {"liquidity_pass":"liquidity_pass", "weekly_setup":"weekly_dual_setup",
                "weekly_buy":"weekly_buy_pass", "quarterly_pass":"quarterly_proxy_pass",
                "fundamental_pass":"fundamental_pass"}
STATUS = {"TECHNICAL_SIGNAL":"技术信号（不等同实际买入）", "NEAR_BUY":"接近买入条件（观察）",
          "WATCH":"观察候选（尚不等于信号）", "REJECT":"未满足入池", "SCARCE_ANNUAL":"年线长期观察",
          "HIGH_QUARTERLY":"季线高优先观察", "STRUCTURE_BROKEN":"结构破坏"}
METRICS = [("weekly_sk", "周线SK"), ("weekly_dk", "周线DK"), ("weekly_lwr2", "周线LWR2"),
           ("weekly_dual_distance", "对吻归一化距离"), ("average_turnover_20d", "近20日平均成交额"),
           ("minimum_turnover", "扫描时成交额门槛")]

def _ro(path):
    p = Path(path).resolve()
    if not p.is_file():
        return None
    c = sqlite3.connect(p.as_uri()+"?mode=ro", uri=True, timeout=3)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA query_only=ON")
    return c

def _exists(c, table):
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None

def normalize_key(market, symbol):
    market, symbol = str(market).strip().upper(), str(symbol).strip().upper()
    if market == "CN" and valid_cn_code(symbol): return market,symbol
    if market == "US" and re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,14}",symbol): return market,symbol
    raise ValueError("A股请输入原始6位代码；美股请输入准确代码。不可猜测补零或跨市场合并。")

def _number(value):
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError, OverflowError):
        return None

def _flag(v):
    if v is True or v == 1 or v == "1": return True
    if v is False or v == 0 or v == "0": return False
    return None

def read_chart(path, market, symbol):
    """Never creates tables, changes data, pulls network, or opens audit archives."""
    market,symbol = normalize_key(market,symbol)
    out = {"bars":[], "name":"", "notice":"", "sources":[], "adjustment":"", "currency":"", "invalid":0, "omitted":0}
    opened = _ro(path)
    if opened is None:
        out["notice"]="本地行情数据库尚未建立；没有K线。"; return out
    with closing(opened) as c:
        c.execute("BEGIN")
        if not (_exists(c,"daily_bars") and _exists(c,"symbol_master")):
            out["notice"]="行情表不完整；不请求网络、不生成K线。"; return out
        blocked,aliases=legacy_identity_gate(c)
        # This read-only view additionally refuses ambiguous canonical aliases even
        # if the archived short code has no overlapping historical dates.
        if (market,symbol) in blocked or (market=="CN" and symbol in aliases):
            out["notice"]="证券身份待核验/审计隔离，禁止普通图表展示。"; return out
        name=c.execute("SELECT company_name FROM symbol_master WHERE market=? AND symbol=?", (market,symbol)).fetchone()
        out["name"]=(name[0] or "") if name else ""
        raw=c.execute("SELECT date,open,high,low,close,volume,currency,adjustment,source FROM daily_bars WHERE market=? AND symbol=? ORDER BY date", (market,symbol)).fetchall()
    if not raw:
        out["notice"]="该股票本地暂无日线；请先完成对应市场的合法行情更新。"; return out
    good=[]
    for r in raw:
        stamp=valid_asof(r["date"])
        op,hi,lo,cl,vol=(_number(r[k]) for k in ("open","high","low","close","volume"))
        if not stamp or any(v is None for v in (op,hi,lo,cl,vol)) or min(op,hi,lo,cl)<=0 or vol<0 or hi<max(op,lo,cl) or lo>min(op,hi,cl):
            out["invalid"]+=1; continue
        good.append(dict(date=stamp,open=op,high=hi,low=lo,close=cl,volume=vol,currency=r["currency"] or "未标注",adjustment=r["adjustment"] or "未标注",source=r["source"] or "未标注"))
    if not good:
        out["notice"]="本地没有结构有效的OHLC记录；未生成图表。"; return out
    base=(good[-1]["currency"],good[-1]["adjustment"]); index=len(good)-1
    while index>0 and (good[index-1]["currency"],good[index-1]["adjustment"])==base: index-=1
    out["bars"]=good[index:]; out["omitted"]=index; out["currency"],out["adjustment"]=base
    out["sources"]=sorted({r["source"] for r in out["bars"]})
    out["notice"]="本机已有历史行情，仅供观察；不代表真实数据、复权或策略已完成专业验收。"
    return out

def aggregate(bars, period):
    """Display aggregate by calendar grouping; timestamps are actual last observed dates."""
    if period=="D": return [dict(b,start=b["date"],count=1) for b in bars]
    def key(d):
        d=date.fromisoformat(d)
        if period=="W": return d+timedelta(days=(4-d.weekday())%7)
        if period=="M": return (d.year,d.month)
        if period=="Q": return (d.year,(d.month-1)//3+1)
        if period=="Y": return d.year
        raise ValueError("不支持的周期")
    out=[]; prev=None
    for b in bars:
        current=key(b["date"])
        if current!=prev:
            out.append(dict(b,start=b["date"],count=1)); prev=current
        else:
            a=out[-1]; a["high"]=max(a["high"],b["high"]); a["low"]=min(a["low"],b["low"])
            a["close"]=b["close"]; a["volume"]+=b["volume"]; a["date"]=b["date"]; a["count"]+=1
    return out

def reference_rules(cfg, market=None):
    # Copy actual scanner profile overlay behavior without invoking scanner.
    result={k:dict(cfg.get(k,{})) for k in ("technical","liquidity","scan","alerts","observation_pool")}
    if market and market in cfg.get("market_profiles",{}):
        for k in ("technical","liquidity","scan"):
            result[k].update(cfg["market_profiles"][market].get(k,{}))
    # Keep only non-sensitive rule values. Never copy SMTP, paths or credentials.
    return {"technical":result["technical"],"liquidity":result["liquidity"],"scan":result["scan"],
            "weights":result["alerts"].get("score_weights",{}),
            "pool":{k:result["observation_pool"].get(k) for k in ("watch_score","near_buy_score")}}

def capture_candidates(candidates, cfg, market_filter):
    """Original result values for the current successful scan, not recomputation."""
    rules=reference_rules(cfg,market_filter)
    return {(str(r["market"]),str(r["symbol"])): {"snapshot":dict(r), "rules":rules}
            for r in candidates.to_dict("records")}

def _matches(record, snapshot):
    if valid_asof(snapshot.get("asof"))!=valid_asof(record.get("last_seen")): return False
    if (snapshot.get("market"),snapshot.get("symbol"))!=(record.get("market"),record.get("symbol")): return False
    if _number(record.get("score"))!=_number(snapshot.get("score")): return False
    return all(_flag(record.get(a))==_flag(snapshot.get(b)) for a,b in SOURCE_FLAGS.items())

def read_selection(pool_path, alerts_path, market, symbol, recent=None):
    market,symbol=normalize_key(market,symbol)
    record={}; details={}; evidence="没有观察池记录"; rules=None
    opened=_ro(pool_path)
    if opened is None: return record,details,evidence,rules
    with closing(opened) as c:
        if not _exists(c,"stock_tracking"): return record,details,evidence,rules
        row=c.execute("SELECT * FROM stock_tracking WHERE market=? AND symbol=?",(market,symbol)).fetchone()
        if row is None: return record,details,evidence,rules
        record=dict(row)
        evidence="本机观察池最近记录；指标原始数值未保留"
        cache=(recent or {}).get((market,symbol),{})
        snap=cache.get("snapshot",{})
        if snap and _matches(record,snap):
            return record,snap,"当前会话最近成功扫描的原始结果",cache.get("rules")
        if _exists(c,"status_history") and valid_asof(record.get("last_seen")):
            rows=c.execute("SELECT details FROM status_history WHERE market=? AND symbol=? AND asof=? ORDER BY id DESC",(market,symbol,record["last_seen"])).fetchall()
        else: rows=[]
    for r in rows:
        try: s=json.loads(r[0] or "{}")
        except (TypeError,ValueError): continue
        if isinstance(s,dict) and _matches(record,s):
            return record,s,"同扫描日历史状态变化记录；非必然是最后一次扫描",None
    opened=_ro(alerts_path)
    if opened is not None:
        with closing(opened) as c:
            if _exists(c,"signal_events") and valid_asof(record.get("last_seen")):
                rows=c.execute("SELECT details FROM signal_events WHERE market=? AND symbol=? AND signal_date=? ORDER BY id DESC",(market,symbol,record["last_seen"])).fetchall()
                for r in rows:
                    try: s=json.loads(r[0] or "{}")
                    except (ValueError,TypeError): continue
                    if isinstance(s,dict) and _matches(record,s):
                        return record,s,"同扫描日历史提醒记录；非必然是最后一次扫描",None
    return record,details,evidence,rules

def _fmt(v):
    n=_number(v)
    return "未保存/未计算" if n is None else f"{n:,.3f}".rstrip("0").rstrip(".")

def explain(record, details, evidence, rules, market):
    """Explain actual stored flags; values are not re-scored or inferred."""
    if not record: return "该股没有观察池入选记录。\n可以看已有K线，但不能编造选股原因。"
    t=rules.get("technical",{}); sk=t.get("skdj",{}); lw=t.get("lwr",{}); dl=t.get("dual_line",{})
    li=rules.get("liquidity",{}); scan=rules.get("scan",{}); pool=rules.get("pool",{})
    lines=[f"记录日期：{record.get('last_seen','未记录')}    当前观察状态：{STATUS.get(record.get('current_status'),record.get('current_status','未记录'))}",
           f"原始评分：{record.get('score','未记录')}    记录来源：{evidence}",
           "", "【理论依据与实际命中情况】"]
    note="是当前配置参考，不声称历史扫描使用了相同门槛。" if "当前会话" not in evidence else "为本次扫描时配置。"
    lines.append(note)
    for flag,label in FLAGS.items():
        val=_flag(record.get(flag))
        lines.append(f"{'通过' if val is True else '未通过' if val is False else '未记录'}：{label}")
    lines += ["",
      f"周线低位：SKDJ({sk.get('n','?')},{sk.get('m1','?')},{sk.get('m2','?')}) 的SK < {sk.get('oversold','?')}；实际SK {_fmt(details.get('weekly_sk'))}。",
      f"反向高位：LWR({lw.get('n','?')},{lw.get('m1','?')},{lw.get('m2','?')}) 的LWR2 > {lw.get('high_zone','?')}；实际LWR2 {_fmt(details.get('weekly_lwr2'))}。",
      f"对吻距离：|SK − (100 − LWR2)| ≤ {dl.get('max_normalized_distance','?')}；实际 {_fmt(details.get('weekly_dual_distance'))}。",
      f"金叉：已完成周K线 SK 从下向上穿过 DK；实际DK {_fmt(details.get('weekly_dk'))}。仅以程序已记录的周线组合通过状态为准，不由SK>DK猜测发生过金叉。",
      f"流动性：最近 {li.get('lookback_days','?')} 日平均成交额门槛 {li.get('minimum_average_turnover',{}).get(market,'?')}；实际 {_fmt(details.get('average_turnover_20d'))}，数据质量 {details.get('turnover_quality','未保存')}。",
      f"季线项：季度代理条件仅辅助（强制：{'是' if scan.get('require_quarterly_proxy') else '否'}），不是多方炮/红三兵的等价验证。",
      f"观察阈值：WATCH ≥ {pool.get('watch_score','?')}；接近买入 ≥ {pool.get('near_buy_score','?')}。但周线信号+流动性同时通过可列技术信号。",
      "","【计分构成与未通过原因】"]
    for key,flag in (("fundamental","fundamental_pass"),("liquidity","liquidity_pass"),("quarterly","quarterly_pass"),("weekly_setup","weekly_setup"),("weekly_buy","weekly_buy")):
        lines.append(f"{FLAGS[flag]}：{'命中' if _flag(record.get(flag)) is True else '未命中' if _flag(record.get(flag)) is False else '未记录'}；参考权重 {rules.get('weights',{}).get(key,'?')}")
    raw=str(record.get("reason") or "未记录")
    lines += [f"原始未通过项：{raw}", "年/月/季红三兵、多方炮、日线K上穿50的完整联动尚未经过R4专业验收，不能当作本次命中。", "图表和状态仅供技术研究，不是买入建议。"]
    if not details: lines.append("需要精确指标数值时，可在合法已缓存行情上重新离线扫描；详情会保留当前会话原始输出。")
    return "\n".join(lines)

class StockDetailWindow:
    def __init__(self, root, market_db, pool_db, alert_db, cfg, market, symbol, recent=None):
        market,symbol=normalize_key(market,symbol)
        self.chart=read_chart(market_db,market,symbol)
        self.window=tk.Toplevel(root); self.window.title(f"{market} {symbol} {self.chart['name']} · K线及入选依据")
        self.window.geometry("1080x760"); self.window.minsize(800,580)
        self.period=tk.StringVar(value="日线"); self.limit=tk.StringVar(value="120")
        title=ttk.Frame(self.window,padding=9);title.pack(fill="x")
        ttk.Label(title,text=f"{'A股' if market=='CN' else '美股'}  {symbol}  {self.chart['name']}",font=("Microsoft YaHei UI",16,"bold")).pack(side="left")
        self.fact=tk.StringVar(value="");ttk.Label(title,textvariable=self.fact).pack(side="right")
        tools=ttk.Frame(self.window,padding=(9,1));tools.pack(fill="x")
        for p in PERIODS: ttk.Radiobutton(tools,text=p,variable=self.period,value=p,command=self.draw).pack(side="left",padx=4)
        ttk.Label(tools,text="显示根数").pack(side="left",padx=(20,3))
        count=ttk.Combobox(tools,width=5,textvariable=self.limit,values=("30","60","120","250","全部"),state="readonly");count.pack(side="left");count.bind("<<ComboboxSelected>>",lambda _:self.draw())
        label=self.chart["notice"]
        if self.chart["bars"]:
            label+=f"  币种：{self.chart['currency']}  复权：{self.chart['adjustment']}  来源：{', '.join(self.chart['sources'])}。"
            label+=f" 异常行跳过 {self.chart['invalid']}，其他复权/币种段未混接 {self.chart['omitted']}。"
        ttk.Label(self.window,text=label,wraplength=1020,foreground="#555",padding=(9,3)).pack(fill="x")
        p=ttk.Panedwindow(self.window,orient="vertical");p.pack(fill="both",expand=True,padx=9,pady=4)
        cf=ttk.Frame(p); p.add(cf,weight=3)
        self.canvas=tk.Canvas(cf,background="#111c2c",highlightthickness=0,height=320)
        self.canvas.pack(fill="both",expand=True); self.canvas.bind("<Configure>",lambda _:self.draw());self.canvas.bind("<Motion>",self.hover)
        self.canvas.bind("<Leave>",lambda _: self.canvas.delete("crosshair"))
        rf=ttk.LabelFrame(p,text="入选原因 · 理论依据与实际指标",padding=6); p.add(rf,weight=2)
        text=tk.Text(rf,wrap="word",font=("Microsoft YaHei UI",10),height=11); scroll=ttk.Scrollbar(rf,orient="vertical",command=text.yview);text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y");text.pack(side="left",fill="both",expand=True)
        # If the market view refuses the stock, do not show archived reasons.
        if "身份待核验" in self.chart["notice"]:
            result="证券身份待核验，K线及观察依据均不得用于普通查询。"
        else:
            record,detail,ev,rules=read_selection(pool_db,alert_db,market,symbol,recent)
            result=explain(record,detail,ev,rules or reference_rules(cfg,market),market)
        text.insert("1.0",result);text.configure(state="disabled")
        self.bars=[]; self.draw()
    def draw(self):
        c=self.canvas;c.delete("all")
        self.bars=aggregate(self.chart["bars"],PERIODS.get(self.period.get(),"D"))
        if self.limit.get()!="全部":
            try: self.bars=self.bars[-int(self.limit.get()):]
            except ValueError: pass
        w=max(c.winfo_width(),300);h=max(c.winfo_height(),170)
        if not self.bars:
            c.create_text(w/2,h/2,text=self.chart["notice"],fill="#d5e7f6",width=w-40); return
        self.left,self.right,self.top,self.bottom=66,w-24,16,h-32
        low=min(b["low"] for b in self.bars);high=max(b["high"] for b in self.bars);pad=max((high-low)*.06,high*.004)
        lo,hi=low-pad,high+pad
        self.step=(self.right-self.left)/len(self.bars)
        y=lambda v:self.top+(hi-v)/(hi-lo)*(self.bottom-self.top)
        for i in range(5):
            value=lo+(hi-lo)*i/4; yy=y(value);c.create_line(self.left,yy,self.right,yy,fill="#405066");c.create_text(self.left-6,yy,text=f"{value:.2f}",anchor="e",fill="#b8c8db")
        for i,b in enumerate(self.bars):
            x=self.left+self.step*(i+.5);col="#ef655d" if b["close"]>=b["open"] else "#48ba85"
            c.create_line(x,y(b["high"]),x,y(b["low"]),fill=col,width=1)
            body=max(1,min(12,self.step*.65));y1,y2=sorted((y(b["open"]),y(b["close"])))
            c.create_rectangle(x-body/2,y1,x+body/2,max(y2,y1+1),fill=col,outline=col)
        for i in sorted(set((0,len(self.bars)//2,len(self.bars)-1))):
            x=self.left+self.step*(i+.5);c.create_text(x,self.bottom+15,text=self.bars[i]["date"],fill="#d1dfec",anchor="center")
        b=self.bars[-1];self.fact.set(f"本地截至 {b['date']} · {len(self.bars)} 根" + ("；末段可能未完成" if self.period.get()!="日线" else ""))
    def hover(self,event):
        if not self.bars:return
        self.canvas.delete("crosshair")
        i=max(0,min(len(self.bars)-1,int((event.x-self.left)/max(self.step,1e-9))))
        b=self.bars[i];x=self.left+self.step*(i+.5)
        self.canvas.create_line(x,self.top,x,self.bottom,fill="#d1dfec",dash=(2,3),tags="crosshair")
        self.fact.set(f"{b['date']} 开{b['open']:.2f} 高{b['high']:.2f} 低{b['low']:.2f} 收{b['close']:.2f} · {b['count']}日原始记录")
