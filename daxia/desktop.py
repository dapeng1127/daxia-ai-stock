from __future__ import annotations
import sys, json, threading
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import pandas as pd

def app_dir():
    if getattr(sys,"frozen",False): return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent

def data_dir():
    # User-writable application data lives under LocalAppData on Windows.
    import os
    base=Path(os.getenv("LOCALAPPDATA",str(Path.home())))
    p=base/"DaxiaAI"; p.mkdir(parents=True,exist_ok=True); return p

def main():
    from daxia.scanner import load_config, scan_market
    from daxia.alerts import run_alerts
    from daxia.observer import update_pool,get_pool,get_history,export_pool
    base=app_dir(); cfg_path=base/"config.json"
    cfg=load_config(cfg_path)
    user_data=data_dir()
    (user_data/"exports").mkdir(parents=True,exist_ok=True)
    db=user_data/"market_data.sqlite3"
    cfg["alerts"]["database"]=str(user_data/"alerts.sqlite3")
    cfg["observation_pool"]["database"]=str(user_data/"observation_pool.sqlite3")
    root=tk.Tk(); root.title("大侠AI全球选股系统 V3.2"); root.geometry("1120x720"); root.minsize(900,600)
    style=ttk.Style(); style.theme_use("vista" if "vista" in style.theme_names() else "clam")
    top=ttk.Frame(root,padding=12); top.pack(fill="x")
    ttk.Label(top,text="大侠AI全球选股系统",font=("Microsoft YaHei UI",18,"bold")).pack(side="left")
    ttk.Label(top,text="V3.2  全球观察池与桌面工作台",font=("Microsoft YaHei UI",10)).pack(side="left",padx=18)
    bar=ttk.Frame(root,padding=(12,0,12,8)); bar.pack(fill="x")
    status_var=tk.StringVar(value=f"数据目录：{user_data} | 行情库：{'已找到' if db.exists() else '尚未导入'}")
    ttk.Label(bar,textvariable=status_var).pack(side="left")
    table_frame=ttk.Frame(root,padding=12); table_frame.pack(fill="both",expand=True)
    cols=("market","symbol","current_status","score","last_seen","last_close","reason")
    tree=ttk.Treeview(table_frame,columns=cols,show="headings")
    labels={"market":"市场","symbol":"代码","current_status":"状态","score":"评分","last_seen":"最近扫描","last_close":"最新收盘价","reason":"未通过条件"}
    widths={"market":70,"symbol":110,"current_status":110,"score":70,"last_seen":120,"last_close":120,"reason":350}
    for c in cols:
        tree.heading(c,text=labels[c]); tree.column(c,width=widths[c],anchor="center" if c!="reason" else "w")
    y=ttk.Scrollbar(table_frame,orient="vertical",command=tree.yview); tree.configure(yscrollcommand=y.set)
    tree.pack(side="left",fill="both",expand=True); y.pack(side="right",fill="y")
    bottom=ttk.Frame(root,padding=12); bottom.pack(fill="x")
    def refresh():
        for item in tree.get_children(): tree.delete(item)
        pool=get_pool(cfg["observation_pool"]["database"])
        for _,r in pool.iterrows():
            tree.insert("", "end", values=tuple(r.get(c,"") for c in cols))
        status_var.set(f"观察池 {len(pool)} 只 | 数据目录：{user_data}")
    def do_scan():
        def worker():
            try:
                if not db.exists(): raise RuntimeError("尚未导入行情数据。请先把标准行情CSV放入数据导入流程。")
                results=scan_market(str(db),cfg,cfg["fundamentals"]["file"])
                candidates,_events,_email=run_alerts(results,cfg)
                changes=update_pool(candidates,cfg["observation_pool"]["database"],cfg)
                root.after(0,lambda:(refresh(),messagebox.showinfo("扫描完成",f"扫描 {len(results)} 只；状态变化 {len(changes)} 条。")))
            except Exception as e:
                root.after(0,lambda:messagebox.showerror("扫描失败",str(e)))
        status_var.set("正在扫描，请稍候……")
        threading.Thread(target=worker,daemon=True).start()
    def import_csv():
        path=filedialog.askopenfilename(title="选择标准化行情CSV",filetypes=[("CSV文件","*.csv")])
        if not path:return
        try:
            from daxia.market_data import import_csv as importer
            stats,rejected=importer(path,str(db))
            messagebox.showinfo("导入完成",f"收到 {stats['received']} 条\\n新增 {stats['inserted']} 条\\n更新 {stats['replaced']} 条\\n拒绝 {stats['rejected']} 条")
            status_var.set("行情数据已导入")
        except Exception as e: messagebox.showerror("导入失败",str(e))
    def import_fundamentals():
        path=filedialog.askopenfilename(title="选择基本面数据CSV",filetypes=[("CSV文件","*.csv")])
        if not path:return
        try:
            import shutil
            target=user_data/"fundamentals.csv"
            shutil.copy2(path,target)
            messagebox.showinfo("导入完成",f"基本面数据已保存：{target}")
        except Exception as e: messagebox.showerror("导入失败",str(e))
    def export_data():
        pool,history=export_pool(cfg["observation_pool"]["database"],user_data/"exports")
        messagebox.showinfo("导出完成",f"观察池和历史记录已导出到：{user_data/'exports'}")
    ttk.Button(bottom,text="刷新观察池",command=refresh).pack(side="left",padx=4)
    ttk.Button(bottom,text="导入行情CSV",command=import_csv).pack(side="left",padx=4)
    ttk.Button(bottom,text="导入基本面CSV",command=import_fundamentals).pack(side="left",padx=4)
    ttk.Button(bottom,text="运行选股扫描",command=do_scan).pack(side="left",padx=4)
    ttk.Button(bottom,text="导出观察档案",command=export_data).pack(side="left",padx=4)
    ttk.Button(bottom,text="退出",command=root.destroy).pack(side="right",padx=4)
    refresh()
    if not db.exists():
        messagebox.showinfo(
            "首次使用提示",
            "欢迎使用大侠AI全球选股系统。\n\n"
            "第一步：导入标准化行情CSV。\n"
            "第二步：导入基本面CSV。\n"
            "第三步：运行选股扫描。\n\n"
            "当前版本不会自动连接券商或下单。"
        )
    root.mainloop()

if __name__=="__main__": main()
