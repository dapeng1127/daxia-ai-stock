"""Supplemental QA only: independent processes, native Tk buttons, synthetic ledger.

Install Pillow in QA only on Windows. Running with --windows-capture requires
native Windows and actual nonblank captures of the application's own HWND.
An explicitly named local-double mode exercises the same process/SQLite
contracts without claiming GUI rendering. No market data/real orders.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import secrets
import subprocess
import sys
import tempfile
import time
import os

# Existing production GUI test helpers; no modifications to original assertions.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_paper_gui_r4 import CFG, TD, NEXT, ui_fixture, set_form, only_pending, select, near, assert_cash, gui

CN, US = "000059", "AAPL"
BASE = 100000.0
BUY_COST = 1001.0003
SELL_PROCEEDS = 1097.8008


def dump(path, item):
    path.write_text(json.dumps(item, indent=2, ensure_ascii=False), encoding="utf-8")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ledger(path):
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as con:
        con.row_factory = sqlite3.Row
        result = {"integrity_check": [r[0] for r in con.execute("PRAGMA integrity_check")],
                  "foreign_key_check": [list(r) for r in con.execute("PRAGMA foreign_key_check")]}
        for table, order in {
            "accounts": "market",
            "positions": "market,symbol",
            "position_lots": "id",
            "orders": "id",
            "paper_order_requests": "trade_date,client_order_id",
            "paper_order_lot_reservations": "client_order_id,lot_id",
            "equity_curve": "market,trade_date",
        }.items():
            result[table] = [dict(r) for r in con.execute(f"SELECT * FROM {table} ORDER BY {order}")]
    assert result["integrity_check"] == ["ok"] and not result["foreign_key_check"], result
    return result


def state(path):
    l = ledger(path)
    # Independent read-only SQL reconciliation: cash movement equals filled
    # order ledger (including fee & tax), positions equal positive lots,
    # each reservation references an active SELL and its actual lot.
    cfg_currency = {"CN": "CNY", "US": "USD"}
    accounts = {a["market"]: a for a in l["accounts"]}
    assert set(accounts) == set(cfg_currency)
    requests = {r["client_order_id"]:r for r in l["paper_order_requests"]}
    fills = {r["client_order_id"]:r for r in l["orders"]}
    assert set(fills) == {k for k, r in requests.items() if r["status"] == "FILLED"}
    for key, fill in fills.items():
        req = requests[key]
        assert fill["price_type"] == "SIMULATED"
        assert all(fill[k] == req[k] for k in ("market", "symbol", "side", "qty"))
        near(fill["price"], req["fill_price"])
        near(fill["commission"], req["commission"])
        near(fill["stamp_duty"], req["stamp_duty"])
    for market, account in accounts.items():
        assert account["currency"] == cfg_currency[market]
        near(account["initial_cash"], BASE)
        expected = sum(
            (1 if r["side"]=="SELL" else -1) * r["qty"]*r["price"]
            -r["commission"]-r["stamp_duty"]
            for r in fills.values() if r["market"] == market)
        near(account["cash"], round(BASE+expected, 4))
    positions = {(r["market"],r["symbol"]):r["qty"] for r in l["positions"]}
    lots = {}
    by_id = {}
    for r in l["position_lots"]:
        key = (r["market"],r["symbol"])
        assert r["qty"] >= 0
        by_id[r["id"]] = r
        if r["qty"] > 1e-9:
            lots[key] = lots.get(key, 0.0) + r["qty"]
    assert positions == lots, (positions, lots)
    reserved_by_lot = {}
    reserved_by_order = {}
    for res in l["paper_order_lot_reservations"]:
        req, lot = requests[res["client_order_id"]], by_id[res["lot_id"]]
        assert req["side"] == "SELL" and req["status"] == "PENDING"
        assert (req["market"],req["symbol"]) == (lot["market"],lot["symbol"])
        assert res["qty"] > 0
        reserved_by_lot[lot["id"]] = reserved_by_lot.get(lot["id"],0)+res["qty"]
        reserved_by_order[req["client_order_id"]] = reserved_by_order.get(req["client_order_id"],0)+res["qty"]
    assert all(q <= by_id[k]["qty"]+1e-9 for k,q in reserved_by_lot.items())
    for cid, req in requests.items():
        if req["status"] == "PENDING" and req["side"] == "SELL":
            near(reserved_by_order[cid], req["qty"])
        else:
            assert cid not in reserved_by_order
    return l


def capture(w, out, label, mode):
    if mode != "windows-capture":
        print("NO SCREENSHOT (explicit local non-Windows verification):", label, flush=True)
        return
    assert sys.platform == "win32", "Windows screenshot requires actual Windows"
    import ctypes
    from ctypes import wintypes
    from PIL import ImageGrab, ImageStat
    window = w.window
    window.deiconify()
    window.lift()
    window.update_idletasks()
    window.update()
    time.sleep(0.35)
    window.update()
    assert window.winfo_ismapped(), "paper Tk window is not mapped"
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    hwnd = user32.GetAncestor(window.winfo_id(), 2)  # GA_ROOT, wrapper window
    assert hwnd, "cannot resolve actual Tk toplevel HWND"
    pid = wintypes.DWORD()
    assert user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) and pid.value == os.getpid()
    title_buffer = ctypes.create_unicode_buffer(512)
    assert user32.GetWindowTextW(hwnd, title_buffer, len(title_buffer))
    assert "仅虚拟模拟" in title_buffer.value, title_buffer.value
    assert user32.IsWindowVisible(hwnd), "native Win32 window not visible"
    rect = wintypes.RECT()
    assert user32.GetWindowRect(hwnd, ctypes.byref(rect))
    # Window-only capture. Do not fall back to a full-screen screenshot (could
    # expose unrelated desktop content). Any unavailable/blank capture fails QA.
    image = ImageGrab.grab(window=int(hwnd)).convert("RGB")
    try:
        width, height = image.size
        assert width >= 500 and height >= 400, image.size
        assert abs(width-(rect.right-rect.left)) < 100 and abs(height-(rect.bottom-rect.top)) < 100, (image.size, list((rect.left,rect.top,rect.right,rect.bottom)))
        st = ImageStat.Stat(image)
        histogram = image.convert("L").histogram()
        used_tones = sum(v > 0 for v in histogram)
        assert used_tones >= 20 and max(st.stddev) >= 5.0, "blank/near-uniform screenshot"
        image_path = out / (label + ".png")
        assert not image_path.exists()
        image.save(image_path)
        meta = {"label":label,"pid":os.getpid(),"platform":sys.platform,
                "hwnd":int(hwnd),"window_title":title_buffer.value,"width":width,"height":height,
                "used_gray_tones":used_tones,"channel_stddev":st.stddev,
                "sha256":sha(image_path),"method":"Pillow ImageGrab.grab(window=actual app HWND)",
                "captured_utc":datetime.now(timezone.utc).isoformat(),
                "dialog_confirmations":"injected deterministic yes (synthetic only)"}
        dump(out/(label+".capture.json"), meta)
        print("PASS actual Windows Tk targeted screenshot:", image_path.name, meta["sha256"], flush=True)
    finally:
        image.close()


def child(args):
    out, data = Path(args.output).resolve(), Path(args.data).resolve()
    # Child phases only accept the parent's newly generated test fixture.
    assert data.name=="synthetic-DaxiaAI" and data.parent.name.startswith("r4-paper-process-qa-")
    assert data.parent.parent==Path(tempfile.gettempdir()).resolve()
    token=os.environ.get("R4_PAPER_PROCESS_QA_TOKEN","")
    assert len(token)==32 and (data.parent/"qa-fixture-token").read_text(encoding="ascii")==token
    db = data/"paper_trading.sqlite3"
    pid = os.getpid()
    mode = args.mode
    assert args.stage in (1,2,3)
    print("START true child process", args.stage, pid, sys.platform, mode, flush=True)
    if args.stage == 1:
        assert not data.exists(), "phase 1 must use a fresh temporary directory"
    else:
        assert db.is_file()
    # Different OS child processes open the same test-only ledger. The root
    # Tk toolkit is real in both native modes. Widget doubles only explicit.
    with ui_fixture(mode != "local-widget-doubles") as (root, messages, confirms, confirmation):
        w = gui.PaperTradingWindow(root, data, CFG)
        cn, us = w.panels["CN"], w.panels["US"]
        try:
            if args.stage==1:
                assert_cash(w,"CN",BASE,BASE,0)
                assert_cash(w,"US",BASE,BASE,0)
                set_form(cn,CN,100,10,TD)
                cn.buy_button.invoke()
                buy = only_pending(w,"CN"); buy_id=buy["client_order_id"]
                near(buy["cash_required"],BUY_COST)
                assert_cash(w,"CN",BASE,BASE-BUY_COST,BUY_COST)
                assert not w.broker.get_positions()
                select(cn,buy_id)
                capture(w,out,"01-cn-buy-pending",mode)
                print("PASS 01 GUI buy handler pending, no holding, exact frozen cash", flush=True)
                cn.fill_button.invoke()
                assert w.broker.get_order(buy_id)["status"]=="FILLED"
                assert_cash(w,"CN",BASE-BUY_COST,BASE-BUY_COST,0)
                assert w.broker.get_positions("CN")[("CN",CN)]["qty"]==100
                assert w.broker.get_sellable_qty("CN",CN,TD)==0
                set_form(cn,CN,100,11,NEXT)
                cn.sell_button.invoke()
                sell=only_pending(w,"CN"); sell_id=sell["client_order_id"]
                assert sell["side"]=="SELL"
                near(sell["proceeds"],SELL_PROCEEDS)
                assert w.broker.get_reserved_qty("CN",CN)==100
                assert w.broker.get_sellable_qty("CN",CN,NEXT)==0
                select(cn,sell_id)
                capture(w,out,"02-cn-holding-sell-frozen-before-exit",mode)
                print("PASS 02 GUI buy handler filled and sell reserves 100 holding", flush=True)
                set_form(us,US,"2.5",20,TD)
                us.buy_button.invoke()
                ubuy=only_pending(w,"US"); us_id=ubuy["client_order_id"]
                uscost=ubuy["cash_required"]
                assert uscost>50
                assert_cash(w,"US",BASE,BASE-uscost,uscost)
                assert_cash(w,"CN",BASE-BUY_COST,BASE-BUY_COST,0)
                select(us,us_id)
                if mode != "local-widget-doubles":
                    w.tabs.select(us.frame)
                capture(w,out,"03-us-pending-cash-before-exit",mode)
                snap=state(db)
                assert len(snap["orders"])==1 and len(snap["paper_order_requests"])==3
                assert len(snap["paper_order_lot_reservations"])==1
                dump(out/"phase1.json",{"pid":pid,"buy_id":buy_id,"sell_id":sell_id,"us_id":us_id,"us_cost":uscost,"ledger":snap})
            elif args.stage==2:
                old=json.loads((out/"phase1.json").read_text(encoding="utf-8"))
                assert pid != old["pid"], "not a fresh process"
                # Verify persisted account, holding, PENDING IDs, row display and
                # reservation; opening GUI must not change logical ledger.
                assert state(db)==old["ledger"], "ledger unexpectedly mutated on GUI process restart"
                assert_cash(w,"CN",BASE-BUY_COST,BASE-BUY_COST,0)
                assert_cash(w,"US",BASE,BASE-old["us_cost"],old["us_cost"])
                assert w.broker.get_positions("CN")[("CN",CN)]["qty"]==100
                assert w.broker.get_reserved_qty("CN",CN)==100
                assert only_pending(w,"CN")["client_order_id"]==old["sell_id"]
                assert only_pending(w,"US")["client_order_id"]==old["us_id"]
                assert old["buy_id"] in cn.orders_tree.get_children()
                assert old["sell_id"] in cn.orders_tree.get_children()
                assert old["us_id"] in us.orders_tree.get_children()
                cn.date.set(NEXT); cn.refresh_button.invoke(); select(cn,old["sell_id"])
                capture(w,out,"04-cn-restored-reservation",mode)
                if mode != "local-widget-doubles":
                    w.tabs.select(us.frame)
                select(us,old["us_id"])
                capture(w,out,"05-us-restored-pending",mode)
                print("PASS 03 true process exit/restart restores cash, holdings and frozen orders", flush=True)
                us.date.set(TD); select(us,old["us_id"]); us.cancel_button.invoke()
                assert w.broker.get_order(old["us_id"])["status"]=="CANCELED"
                assert_cash(w,"US",BASE,BASE,0)
                before_duplicate=state(db)
                us.cancel_button.invoke()
                assert state(db)==before_duplicate
                capture(w,out,"06-us-cancel-releases-cash",mode)
                print("PASS 04 US cancel releases exact cash once, other market unchanged", flush=True)
                if mode != "local-widget-doubles":
                    w.tabs.select(cn.frame)
                cn.date.set(NEXT); select(cn,old["sell_id"]); cn.cancel_button.invoke()
                assert w.broker.get_order(old["sell_id"])["status"]=="CANCELED"
                assert w.broker.get_reserved_qty("CN",CN)==0
                assert w.broker.get_sellable_qty("CN",CN,NEXT)==100
                before_duplicate=state(db)
                cn.cancel_button.invoke()
                assert state(db)==before_duplicate
                capture(w,out,"07-cn-cancel-releases-holding",mode)
                print("PASS 05 CN cancel releases holding once, no cash mutation", flush=True)
                set_form(cn,CN,100,11,NEXT); cn.sell_button.invoke()
                sell=only_pending(w,"CN"); sell_id=sell["client_order_id"]
                assert sell_id!=old["sell_id"]
                select(cn,sell_id); cn.fill_button.invoke()
                assert w.broker.get_order(sell_id)["status"]=="FILLED"
                assert not w.broker.get_positions()
                assert not w.broker.get_pending_orders()
                final=BASE-BUY_COST+SELL_PROCEEDS
                assert_cash(w,"CN",final,final,0)
                assert_cash(w,"US",BASE,BASE,0)
                capture(w,out,"08-cn-sell-filled-final-cash",mode)
                snap=state(db)
                assert len(snap["orders"])==2 and len(snap["paper_order_requests"])==4
                assert [x["status"] for x in snap["paper_order_requests"]].count("CANCELED")==2
                assert not snap["positions"] and not snap["paper_order_lot_reservations"]
                print("PASS 06 actual sell fill and SQL reconciliation", flush=True)
                dump(out/"phase2.json",{"pid":pid,"phase1_pid":old["pid"],"final_sell_id":sell_id,"ledger":snap})
            else:
                old=json.loads((out/"phase2.json").read_text(encoding="utf-8"))
                assert pid not in (old["pid"],old["phase1_pid"])
                assert state(db)==old["ledger"], "final ledger mutated on third process startup"
                final=BASE-BUY_COST+SELL_PROCEEDS
                assert_cash(w,"CN",final,final,0); assert_cash(w,"US",BASE,BASE,0)
                assert not w.broker.get_positions()
                assert not w.broker.get_pending_orders()
                capture(w,out,"09-final-restart-restored-account",mode)
                dump(out/"phase3.json",{"pid":pid,"phase1_pid":old["phase1_pid"],"phase2_pid":old["pid"],"ledger":state(db)})
                print("PASS 07 third process restores final balances, no positions, no pending/reservations", flush=True)
        finally:
            w.close()
            root.update_idletasks()
    print("PASS actual child clean GUI context close/process exit",args.stage,pid,flush=True)


def main(args):
    if args.stage:
        child(args)
        return
    out=Path(args.output).resolve()
    out.mkdir(parents=True,exist_ok=False)
    assert args.mode != "windows-capture" or sys.platform=="win32", "Windows evidence cannot be substituted"
    # No user DB location accepts input. Parent creates fresh temporary directory.
    with tempfile.TemporaryDirectory(prefix="r4-paper-process-qa-") as tmp:
        data=Path(tmp)/"synthetic-DaxiaAI"
        token=secrets.token_hex(16)
        (Path(tmp)/"qa-fixture-token").write_text(token,encoding="ascii")
        for stage in (1,2,3):
            command=[sys.executable,"-u",str(Path(__file__).resolve()),"--mode",args.mode,
                     "--output",str(out),"--stage",str(stage),"--data",str(data)]
            proc=subprocess.run(command,capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=150,
                                env={**os.environ,"PYTHONIOENCODING":"utf-8","R4_PAPER_PROCESS_QA_TOKEN":token})
            (out/f"phase{stage}.stdout.log").write_text(proc.stdout,encoding="utf-8")
            (out/f"phase{stage}.stderr.log").write_text(proc.stderr,encoding="utf-8")
            print(proc.stdout, end="",flush=True)
            if proc.stderr: print(proc.stderr,file=sys.stderr,flush=True)
            assert proc.returncode==0,(stage,proc.returncode)
        images=sorted(out.glob("*.png"))
        if args.mode=="windows-capture":
            assert len(images)==9, [p.name for p in images]
            assert len({sha(p) for p in images}) >= 5, "capture states did not change"
        else:
            assert not images, "local mode does not create GUI screenshots"
        phases=[json.loads((out/f"phase{i}.json").read_text(encoding="utf-8")) for i in (1,2,3)]
        assert len({x["pid"] for x in phases})==3
        assert phases[1]["ledger"]==phases[2]["ledger"]
        dump(out/"result.json",{"result":"PASS","mode":args.mode,"platform":sys.platform,
              "windows_source_native_tk":args.mode=="windows-capture",
              "frozen_exe_gui":False,"real_orders":False,"synthetic_only":True,
              "process_ids":[x["pid"] for x in phases],
              "screenshot_count":len(images),"screenshots":{p.name:sha(p) for p in images},
              "final_cny":round(BASE-BUY_COST+SELL_PROCEEDS,4),"final_usd":BASE,
              "database_reconciled":True,"ledger_is_fresh_temporary_fixture":True})
        print("PASS all three independent children and final SQLite reconciliation",flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--mode",choices=["windows-capture","local-native-no-screenshot","local-widget-doubles"],required=True)
    p.add_argument("--output",required=True)
    p.add_argument("--stage",type=int,choices=[1,2,3])
    p.add_argument("--data")
    a=p.parse_args()
    if a.stage and not a.data:
        p.error("child stage requires fixture path")
    main(a)
