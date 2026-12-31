"""Offline actual UI handlers + SQLite. Optional --native exercises real Tk.

No live quotes, strategy signals, or actual broker.  Default uses only widget
doubles; --native deliberately requires functioning Tk/display and fails if
unavailable.  Dialog confirmations are injected so CI can run deterministically.
"""
from contextlib import ExitStack, contextmanager, closing
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import traceback
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia import desktop, paper_gui as gui

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
TD = "2026-06-15"
NEXT = "2026-06-16"
WEEKEND = "2026-06-20"


class Widget:
    """Minimal Tk toolkit double; broker and UI callbacks remain actual."""
    def __init__(self, *args, **kw):
        self.kw = dict(kw)
        self.exists = True

    def __getattr__(self, name):
        return lambda *a, **k: None

    def __str__(self):
        return f"widget-{id(self)}"

    def configure(self, **kw):
        self.kw.update(kw)

    def destroy(self):
        self.exists = False

    def winfo_exists(self):
        return self.exists


class Variable:
    def __init__(self, master=None, value=""):
        self.value = value

    def set(self, value):
        self.value = value

    def get(self):
        return self.value


class Tree(Widget):
    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.rows = {}
        self._selection = ()
        self.seq = 0

    def insert(self, parent, where, iid=None, values=()):
        if iid is None:
            self.seq += 1
            iid = str(self.seq)
        self.rows[iid] = tuple(values)
        return iid

    def get_children(self):
        return list(self.rows)

    def delete(self, iid):
        self.rows.pop(iid, None)
        if iid in self._selection:
            self._selection = ()

    def selection(self):
        return self._selection

    def selection_set(self, iid):
        self._selection = (iid,)

    def item(self, iid, option):
        assert option == "values"
        return self.rows[iid]


class Button(Widget):
    def invoke(self):
        if self.kw.get("state") != "disabled":
            return self.kw["command"]()


class Notebook(Widget):
    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.selected = ""

    def add(self, page, **kw):
        if not self.selected:
            self.selected = str(page)

    def select(self):
        return self.selected


@contextmanager
def ui_fixture(native):
    # Tk real native rendering only when explicitly requested, no false skip.
    with ExitStack() as stack:
        if not native:
            for name, value in {"Toplevel": Widget, "StringVar": Variable, "Tk": Widget}.items():
                stack.enter_context(patch.object(gui.tk, name, value))
            for name in ("Frame", "LabelFrame", "Label", "Entry", "Scrollbar"):
                stack.enter_context(patch.object(gui.ttk, name, Widget))
            for name, value in {"Treeview": Tree, "Button": Button, "Notebook": Notebook}.items():
                stack.enter_context(patch.object(gui.ttk, name, value))
        root = gui.tk.Tk()
        root.withdraw()
        messages = []
        confirms = []
        stack.enter_context(patch.object(gui.messagebox, "showerror", side_effect=lambda title,text,**kw: messages.append((True,text))))
        stack.enter_context(patch.object(gui.messagebox, "showinfo", side_effect=lambda title,text,**kw: messages.append((False,text))))
        confirmation = stack.enter_context(patch.object(gui.messagebox, "askyesno",
                          side_effect=lambda title,text,**kw: (confirms.append(text) or True)))
        try:
            yield root, messages, confirms, confirmation
        finally:
            root.destroy()


def set_form(panel, symbol, qty, px, td=TD):
    panel.symbol.set(symbol)
    panel.qty.set(str(qty))
    panel.price.set(str(px))
    panel.date.set(td)


def only_pending(workspace, market):
    rows = workspace.broker.get_pending_orders(market)
    assert len(rows) == 1, rows
    return rows[0]


def select(panel, cid):
    assert cid in panel.orders_tree.get_children(), cid
    panel.orders_tree.selection_set(cid)


def near(actual, expected):
    assert abs(actual - expected) < 1e-8, (actual, expected)


def assert_cash(workspace, market, total, available, frozen):
    values = workspace.broker.get_cash_breakdown(market)
    for key, val in zip(("cash", "available_cash", "frozen_cash"), (total, available, frozen)):
        near(values[key], val)
    panel = workspace.panels[market]
    for val in (total, available, frozen):
        assert gui._money(val, panel.currency) in panel.balance.get(), panel.balance.get()


def run_suite(native):
    with tempfile.TemporaryDirectory(prefix="r4-paper-gui-fixture-") as tmp, ui_fixture(native) as f:
        root, messages, confirms, confirmation = f
        user_data = Path(tmp) / "DaxiaAI"
        # Fail closed; don't even open a ledger when config not explicitly simulated.
        for key, val in (("enabled", False), ("simulated_only", False), ("simulated_only", "true")):
            unsafe = deepcopy(CFG); unsafe["paper_trading"][key] = val
            try:
                gui.PaperTradingWindow(root, user_data, unsafe)
            except ValueError:
                pass
            else:
                raise AssertionError("unsafe paper configuration accepted")
            assert not user_data.exists()
        w = gui.PaperTradingWindow(root, user_data, CFG)
        cn, us = w.panels["CN"], w.panels["US"]
        root.update_idletasks()
        assert w.broker.db_path == user_data / "paper_trading.sqlite3"
        assert {p.name for p in user_data.iterdir()} == {"paper_trading.sqlite3"}
        assert_cash(w, "CN", 100000, 100000, 0)
        assert_cash(w, "US", 100000, 100000, 0)
        print("PASS explicit simulated-only config, isolated DB path, CN CNY / US USD accounts")

        # Invalid data never reach confirmation. Backend still protects correct lot sizes.
        for symbol, qty, price, day in (
            ("59", 100, 10, TD), ("000059", "NaN", 10, TD), ("000059", "1e3", 10, TD),
            ("000059", 100, "Infinity", TD), ("000059", "100.5", 10, TD),
            ("000059", 100, 10, TD+"junk"), ("000059", 100, 10, "2026-02-30"),
        ):
            count = len(confirms)
            set_form(cn, symbol, qty, price, day)
            cn.buy_button.invoke()
            assert len(confirms) == count, (symbol,qty,price,day)
            assert not w.broker.get_pending_orders()
        set_form(cn, "000059", 10, 10)
        cn.buy_button.invoke()  # actual broker rejects CN lot, no side effects
        assert not w.broker.get_pending_orders()
        set_form(cn, "000059", 100, 10, WEEKEND)
        cn.buy_button.invoke()  # actual holiday/closed-date gate
        assert not w.broker.get_pending_orders()
        set_form(cn,"000059",100000,10)
        cn.buy_button.invoke()  # actual insufficient funds gate
        assert not w.broker.get_pending_orders()
        assert not w.broker.get_positions()
        print("PASS validation: malformed/short code, date, NaN/Infinity, precision, A-share lot/closed/insufficient cash")

        # Decline and nested double-click cannot start any orders.
        set_form(cn, "000059", 100, 10)
        with patch.object(gui.messagebox, "askyesno", return_value=False):
            cn.buy_button.invoke()
        assert not w.broker.get_pending_orders()
        set_form(us, "AAPL", "2.5", 20)
        set_form(cn, "000059", 100, 10)
        def nested_modal(*args, **kwargs):
            # Simulates another native event in nested confirmation dialog.
            assert w.busy
            cn.submit("BUY")
            us.submit("BUY")
            return True
        with patch.object(gui.messagebox, "askyesno", side_effect=nested_modal):
            cn.buy_button.invoke()
        a = only_pending(w,"CN")
        assert not w.broker.get_pending_orders("US")
        assert a["symbol"] == "000059" and a["status"] == "PENDING"
        near(a["cash_required"], 1001.0003)
        cid = a["client_order_id"]
        assert cid in cn.orders_tree.get_children() and cid not in us.orders_tree.get_children()
        assert "待成交" in str(cn.orders_tree.item(cid,"values"))
        assert "—（未成交）" in str(cn.orders_tree.item(cid,"values"))
        assert_cash(w, "CN", 100000, 100000-a["cash_required"], a["cash_required"])
        assert_cash(w, "US", 100000, 100000, 0)
        cn.buy_button.invoke()  # queued duplicate: inputs cleared, no new request
        assert only_pending(w, "CN")["client_order_id"] == cid
        assert not w.broker.get_positions()
        print("PASS confirmation cancellation/reentry/double-click; actual PENDING buy and exact frozen cash")

        # Restart persistence: can cancel even on closed session date (no market execution).
        w.close(); root.update_idletasks()
        w = gui.PaperTradingWindow(root, user_data, CFG)
        cn, us = w.panels["CN"], w.panels["US"]
        assert_cash(w, "CN", 100000, 100000-a["cash_required"], a["cash_required"])
        assert only_pending(w,"CN")["client_order_id"] == cid
        select(cn,cid)
        cn.date.set("2026-06-14"); cn.cancel_button.invoke()
        assert only_pending(w,"CN")["client_order_id"] == cid
        select(cn,cid); cn.date.set(WEEKEND)
        with patch.object(gui.messagebox,"askyesno",return_value=False):
            cn.cancel_button.invoke()
        assert only_pending(w,"CN")["client_order_id"] == cid
        select(cn,cid); cn.cancel_button.invoke()
        assert w.broker.get_order(cid)["status"] == "CANCELED"
        assert "已撤单" in str(cn.orders_tree.item(cid,"values"))
        assert "—（未成交）" in str(cn.orders_tree.item(cid,"values"))
        assert_cash(w,"CN",100000,100000,0)
        cn.cancel_button.invoke()  # reject second cancellation
        assert_cash(w,"CN",100000,100000,0)
        print("PASS persisted PENDING restart, invalid earlier close, declined cancel, weekend cancel releases exact funds once")

        # New CN buy: pending then manual fill at same date, sell T+1 and exact lots.
        set_form(cn, "000059", 100, 10)
        cn.buy_button.invoke(); b = only_pending(w,"CN"); cid=b["client_order_id"]
        select(cn,cid); cn.date.set(WEEKEND); cn.fill_button.invoke()
        assert w.broker.get_order(cid)["status"] == "PENDING"
        select(cn,cid); cn.date.set(TD); cn.fill_button.invoke()
        assert w.broker.get_order(cid)["status"] == "FILLED"
        assert "已成交" in str(cn.orders_tree.item(cid,"values"))
        assert "-"+gui._money(b["cash_required"],"CNY") in str(cn.orders_tree.item(cid,"values"))
        assert_cash(w,"CN",100000-b["cash_required"],100000-b["cash_required"],0)
        assert w.broker.get_positions("CN")[("CN","000059")]["qty"] == 100
        assert w.broker.get_sellable_qty("CN","000059",TD)==0
        cn.fill_button.invoke()
        assert len(w.broker.get_lots("CN")) == 1
        set_form(cn,"000059",100,11,TD); cn.sell_button.invoke()
        assert not w.broker.get_pending_orders("CN")
        set_form(cn,"000059",100,11,NEXT); cn.sell_button.invoke()
        sell=only_pending(w,"CN"); sellcid=sell["client_order_id"]
        assert w.broker.get_reserved_qty("CN","000059")==100
        assert w.broker.get_sellable_qty("CN","000059",NEXT)==0
        assert_cash(w,"CN",100000-b["cash_required"],100000-b["cash_required"],0)
        select(cn,sellcid); cn.cancel_button.invoke()
        assert w.broker.get_reserved_qty("CN","000059")==0
        assert w.broker.get_sellable_qty("CN","000059",NEXT)==100
        set_form(cn,"000059",100,11,NEXT); cn.sell_button.invoke()
        sell=only_pending(w,"CN"); select(cn,sell["client_order_id"]); cn.fill_button.invoke()
        assert not w.broker.get_positions("CN")
        assert "+"+gui._money(sell["proceeds"],"CNY") in str(cn.orders_tree.item(sell["client_order_id"],"values"))
        near(sell["proceeds"],1097.8008)  # 10.9945*100 minus configured fees and duty
        total=100000-b["cash_required"]+sell["proceeds"]
        assert_cash(w,"CN",total,total,0)
        assert_cash(w,"US",100000,100000,0)
        print("PASS explicit fill/duplicate protection, A-share T+1, sell quantity freeze/release/fill, exact virtual book")

        # US supports fractional shares, has separate currency and immediate same-day sell.
        set_form(us,"AAPL","2.5",20,TD)
        us.buy_button.invoke(); ub=only_pending(w,"US"); select(us,ub["client_order_id"])
        assert_cash(w,"US",100000,100000-ub["cash_required"],ub["cash_required"])
        assert_cash(w,"CN",total,total,0)
        us.fill_button.invoke()
        assert w.broker.get_sellable_qty("US","AAPL",TD)==2.5
        set_form(us,"AAPL","2.5",21,TD); us.sell_button.invoke()
        sl=only_pending(w,"US"); select(us,sl["client_order_id"]); us.fill_button.invoke()
        assert not w.broker.get_positions()
        us_total=100000-ub["cash_required"]+sl["proceeds"]
        assert_cash(w,"US",us_total,us_total,0)
        assert_cash(w,"CN",total,total,0)
        assert all(row["market"]=="US" for row in gui.read_order_history(w.broker,"US"))
        assert all(row["market"]=="CN" for row in gui.read_order_history(w.broker,"CN"))
        print("PASS US fractional same-day virtual orders and strict market/currency history isolation")

        # Force post-COMMIT exception: readback of the stable CID must prevent repeat.
        submit_original=w.broker.submit_order
        def committed_then_fail(*a,**kw):
            result=submit_original(*a,**kw)
            assert result["ok"]
            raise RuntimeError("synthetic readback fault after commit")
        set_form(cn,"000059",100,10,TD)
        with patch.object(w.broker,"submit_order",side_effect=committed_then_fail):
            cn.buy_button.invoke()
        assert len(w.broker.get_pending_orders("CN")) == 1
        assert cn.symbol.get()=="" and cn.qty.get()=="" and cn.price.get()==""
        cn.buy_button.invoke()
        same=only_pending(w,"CN")
        cn.refresh_button.invoke(); select(cn,same["client_order_id"]); cn.cancel_button.invoke()
        assert not w.broker.get_pending_orders()
        assert_cash(w,"CN",total,total,0)
        # Historical legacy row with no request row still available (read-only adapter).
        with closing(sqlite3.connect(w.broker.db_path)) as con, con:
            con.execute("DELETE FROM paper_order_requests WHERE client_order_id=?", (ub["client_order_id"],))
        us.refresh_button.invoke()
        old=us.orders[ub["client_order_id"]]
        assert old["status"]=="FILLED" and old["symbol"]=="AAPL"
        assert "已成交" in str(us.orders_tree.item(ub["client_order_id"],"values"))
        assert "历史未记录" in str(us.orders_tree.item(ub["client_order_id"],"values"))
        assert any("异常" in text for err,text in messages if err)
        print("PASS post-commit error readback (no duplicate) and immutable legacy executed-order display")
        w.close()


def test_entrypoint_native():
    """Native desktop startup opens the actual nested new window via its button."""
    with tempfile.TemporaryDirectory(prefix="r4-paper-desktop-") as tmp, patch.dict(os.environ, {"LOCALAPPDATA": tmp}):
        root_holder = []
        errors = []
        original = desktop.tk.Tk
        def all_children(widget):
            for child in widget.winfo_children():
                yield child
                yield from all_children(child)
        def drive(root):
            try:
                button = next(w for w in all_children(root)
                              if isinstance(w, desktop.ttk.Button) and w.cget("text") == "模拟交易（仅虚拟）")
                assert not (Path(tmp)/"DaxiaAI"/"paper_trading.sqlite3").exists()
                button.invoke(); root.update_idletasks()
                assert (Path(tmp)/"DaxiaAI"/"paper_trading.sqlite3").exists()
                windows = [w for w in all_children(root) if isinstance(w, desktop.tk.Toplevel)]
                assert len(windows)==1 and "仅虚拟模拟" in windows[0].title()
                button.invoke()
                assert len([w for w in all_children(root) if isinstance(w, desktop.tk.Toplevel)]) == 1
            except BaseException:
                errors.append(traceback.format_exc())
            finally:
                root.destroy()
        def make_root(*args, **kw):
            root = original(*args, **kw)
            root_holder.append(root)
            root.after(50, lambda: drive(root))
            return root
        with patch.object(desktop.tk,"Tk",side_effect=make_root), \
             patch.object(desktop.messagebox,"showinfo",return_value=None), \
             patch.object(desktop.messagebox,"showerror",side_effect=lambda *a,**k: errors.append(str(a))):
            desktop.main()
        assert root_holder and not errors, errors
    print("PASS real native desktop entrypoint, isolated DB lazy creation and singleton window")


def test_build_label():
    with tempfile.TemporaryDirectory(prefix="r4-build-label-") as tmp:
        base = Path(tmp)
        (base / "VERSION").write_text("3.5.0-beta.13\n", encoding="utf-8")
        assert desktop.display_app_version(base, CFG) == "V3.5.0-beta.13（构建未识别）"
        (base / "BUILD_SHA").write_text("1"*40+"\n", encoding="ascii")
        assert desktop.read_build_sha(base) == "1"*40
        assert desktop.display_app_version(base, CFG) == "R4 QA 1111111（基础版本 V3.5.0-beta.13；构建标记）"
        (base / "BUILD_SHA").write_bytes(b"F"*40+b"\r\n")
        assert desktop.read_build_sha(base) == "f"*40
        for invalid in ("x"*40, "1"*39, "1"*41, "1"*40+"extra", "1"*300, "1"*40+" "*300+"X", " "+"1"*40):
            (base / "BUILD_SHA").write_text(invalid, encoding="ascii")
            assert desktop.read_build_sha(base) is None
            assert "构建未识别" in desktop.display_app_version(base, CFG)
    print("PASS optional strict build-marker label, base version/config unchanged; not binary authentication")


if __name__ == "__main__":
    native = "--native" in sys.argv[1:]
    run_suite(native)
    test_build_label()
    if native:
        test_entrypoint_native()
    print("PASS R4 simulated GUI " + ("native Tk (injected dialogs)" if native else "widget doubles") + " / SQLite; no real market data, no real trades")
