"""Explicit, offline paper-trading UI; no source of market prices or broker API.

The simulation ledger and validation stay in PaperBroker.  The window accepts a
manual reference quote and simulates an unfilled request first; fill/cancel is
an independent user-approved operation.  Never use observer signals as orders.
"""
from __future__ import annotations

from contextlib import closing
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import sqlite3
from uuid import uuid4
import tkinter as tk
from tkinter import ttk, messagebox

from daxia.paper_broker import PaperBroker

MARKETS = {"CN": ("A股", "CNY"), "US": ("美股", "USD")}
SIDES = {"BUY": "买入", "SELL": "卖出"}
STATES = {"PENDING": "待成交", "FILLED": "已成交", "CANCELED": "已撤单"}
NUMERIC = re.compile(r"[0-9]{1,11}(?:\.[0-9]{1,8})?\Z")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
CN_SYMBOL = re.compile(r"[0-9]{6}\Z")
US_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.\-^/+]{0,31}\Z")


def simulation_enabled(cfg):
    paper = cfg.get("paper_trading")
    return isinstance(paper, dict) and paper.get("enabled") is True and paper.get("simulated_only") is True


def parse_date(text):
    text = str(text).strip()
    if not DATE.fullmatch(text):
        raise ValueError("模拟交易日期必须为 YYYY-MM-DD")
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise ValueError("模拟交易日期无效，请检查年月日") from None


def _number(text, name):
    # Only plain decimal input; no scientific notation, grouping, NaN/Inf.
    text = str(text).strip()
    if not NUMERIC.fullmatch(text):
        raise ValueError(f"{name}请输入正数，最多八位小数")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"{name}无效") from None
    if value <= 0 or value > Decimal("10000000000"):
        raise ValueError(f"{name}必须为有效正数且不超过账本精度范围")
    return value


def parse_order(market, side, symbol, qty, price, trade_date):
    if market not in MARKETS or side not in SIDES:
        raise ValueError("市场或买卖方向无效")
    symbol = str(symbol).strip().upper()
    valid_symbol = CN_SYMBOL if market == "CN" else US_SYMBOL
    if not valid_symbol.fullmatch(symbol):
        raise ValueError("A股代码必须明确输入6位数字，不能推测补零" if market == "CN" else "美股代码格式无效")
    quantity = _number(qty, "数量")
    quote = _number(price, "手工参考价")
    if market == "CN" and quantity != quantity.to_integral_value():
        raise ValueError("A股数量必须为整数")
    # Preserve Decimal through broker's rounding; no second fee/slippage calculator.
    return (market, side, symbol, quantity, quote, parse_date(trade_date))


def read_order_history(broker, market, closed_limit=200):
    """Read-only adapter: all pending plus a bounded list of recent closed orders.

    R4 broker has no list-all API; legacy executed orders are displayed unchanged.
    This connection is read-only, never creates tables, changes orders or exports
    the sensitive ledger.  All changes use the broker transaction API.
    """
    if market not in MARKETS:
        raise ValueError("invalid market")
    with closing(sqlite3.connect(broker.db_path.resolve().as_uri() + "?mode=ro", uri=True)) as con:
        con.row_factory = sqlite3.Row
        con.execute("BEGIN")
        columns = """client_order_id,trade_date,market,symbol,side,qty,
            reference_price,fill_price,commission,stamp_duty,cash_required,proceeds,
            status,closed_date"""
        pending = con.execute(f"""SELECT {columns} FROM paper_order_requests
            WHERE market=? AND status='PENDING' ORDER BY trade_date DESC,client_order_id""", (market,)).fetchall()
        closed = con.execute(f"""SELECT * FROM (
            SELECT {columns} FROM paper_order_requests WHERE market=? AND status<>'PENDING'
            UNION ALL
            SELECT o.client_order_id,o.trade_date,o.market,o.symbol,o.side,o.qty,
              o.reference_price,o.price,o.commission,o.stamp_duty,NULL,NULL,
              'FILLED',o.trade_date
            FROM orders o WHERE o.market=? AND NOT EXISTS (
              SELECT 1 FROM paper_order_requests p WHERE p.client_order_id=o.client_order_id)
            ) ORDER BY closed_date DESC,trade_date DESC,client_order_id LIMIT ?""",
            (market, market, closed_limit)).fetchall()
        con.execute("COMMIT")
    return [dict(row) for row in (*pending, *closed)]


ERROR_TEXT = {
    "market_closed": "所选市场当天休市",
    "calendar_coverage_missing": "所选日期超出已覆盖交易日历，禁止模拟成交或挂单",
    "insufficient_cash": "可用资金不足（请检查未成交挂单的冻结资金）",
    "insufficient_position": "持仓数量不足",
    "insufficient_sellable_position": "可卖数量不足，可能已有卖出挂单冻结持仓",
    "cn_t_plus_1_violation": "A股持仓尚未达到T+1可卖日期",
    "cn_odd_lot_violation": "A股零股规则不满足",
    "cn_non_integer_qty": "A股数量必须为整数",
    "invalid_trade_date": "成交/撤单日期不能早于原挂单日期，或日期无效",
    "invalid_price_or_qty": "价格或数量不满足账本精度与金额限制",
    "duplicate_order": "相同模拟请求已存在，未创建重复挂单",
    "order_already_filled": "订单已成交，不可再成交或撤销成交",
    "order_cancelled": "订单已撤单，不可再成交",
    "unknown_order": "订单不存在，请刷新",
    "market_mismatch": "当前市场与原订单市场不同，操作已拒绝",
}


def _error(result):
    key = str(result.get("error", "unknown_error"))
    if key.startswith("cn_lot_size_violation"):
        label = "A股买入数量必须为配置整手数量的倍数"
    else:
        label = ERROR_TEXT.get(key, "模拟账本拒绝该操作")
    return f"{label}\n({key})"


def _money(value, currency):
    return "—" if value is None else f"{float(value):,.4f} {currency}"


def _cash_delta(row, currency):
    """Show actual settled cash movement, never a pending reservation."""
    if row["status"] != "FILLED":
        return "—（未成交）"
    key = "cash_required" if row["side"] == "BUY" else "proceeds"
    value = row[key]
    if value is None:
        return "历史未记录"
    # Amount comes from the broker's original stored request, not re-pricing.
    prefix = "-" if row["side"] == "BUY" else "+"
    return prefix + _money(value, currency)


def _num(value):
    if value is None:
        return "—"
    return f"{float(value):.8f}".rstrip("0").rstrip(".")


class MarketPanel:
    """One fixed market; account, inputs and selected order never cross tabs."""
    def __init__(self, workspace, parent, market):
        self.workspace = workspace
        self.market = market
        self.label, self.currency = MARKETS[market]
        self.frame = ttk.Frame(parent, padding=8)
        self.date = tk.StringVar(master=self.frame, value=date.today().isoformat())
        self.symbol = tk.StringVar(master=self.frame, value="")
        self.qty = tk.StringVar(master=self.frame, value="")
        self.price = tk.StringVar(master=self.frame, value="")
        self.balance = tk.StringVar(master=self.frame, value="待读取本地模拟账本")
        self.notice = tk.StringVar(master=self.frame, value="")
        self.orders = {}
        self.buttons = []
        self._unresolved_cid = None
        readout = ttk.LabelFrame(self.frame, text=f"{self.label}独立虚拟账户（{self.currency}）", padding=8)
        readout.pack(fill="x", pady=(0,5))
        ttk.Label(readout, textvariable=self.balance, justify="left").pack(anchor="w")
        form = ttk.LabelFrame(self.frame, text="手工模拟挂单（非交易所报价）", padding=8)
        form.pack(fill="x", pady=(0,5))
        fields = (("模拟交易日期", self.date, 13), ("证券代码（未核验）", self.symbol, 18),
                  ("数量（股）", self.qty, 12), (f"参考价（{self.currency}）", self.price, 16))
        for i, (name, var, width) in enumerate(fields):
            ttk.Label(form, text=name).grid(row=0, column=i, sticky="w", padx=4)
            ttk.Entry(form, textvariable=var, width=width).grid(row=1, column=i, sticky="ew", padx=4, pady=(2,3))
            form.columnconfigure(i, weight=1)
        actions = ttk.Frame(form)
        actions.grid(row=2, column=0, columnspan=4, sticky="w", pady=(4,0))
        self.buy_button = self._button(actions, "模拟买入挂单", lambda: self.submit("BUY"))
        self.sell_button = self._button(actions, "模拟卖出挂单", lambda: self.submit("SELL"))
        ttk.Label(actions, text="仅挂单，不会自动成交。").pack(side="left", padx=8)
        holdings_frame = ttk.LabelFrame(self.frame, text="持仓（可卖数量以输入模拟日期计算；冻结为卖出挂单保留）", padding=4)
        holdings_frame.pack(fill="both", expand=True, pady=(0,5))
        self.holdings_tree = self._table(holdings_frame, (
            ("symbol", "代码", 95), ("qty", "总数量", 110), ("sellable", "可卖", 110),
            ("reserved", "已冻结", 110), ("cost", f"平均成本 {self.currency}", 150),
            ("date", "最早持仓日期", 130)), height=3)
        orders_frame = ttk.LabelFrame(self.frame, text="模拟订单（全部待成交 + 最近200笔已结束；无自动撮合/部分成交）", padding=4)
        orders_frame.pack(fill="both", expand=True)
        order_actions = ttk.Frame(orders_frame)
        order_actions.pack(fill="x")
        self.fill_button = self._button(order_actions, "选中挂单：模拟成交", lambda: self.close_order(False))
        self.cancel_button = self._button(order_actions, "选中挂单：撤单", lambda: self.close_order(True))
        self.refresh_button = self._button(order_actions, "刷新账本/核对日期", self.refresh)
        ttk.Label(order_actions, text="成交/撤单使用上面输入的日期。").pack(side="left", padx=8)
        self.orders_tree = self._table(orders_frame, (
            ("status", "阶段", 83), ("symbol", "代码", 95), ("side", "方向", 58),
            ("qty", "数量", 85), ("reference", "手工参考价", 100), ("fill", "模拟成交价/预计", 110),
            ("fee", "手续费", 85), ("duty", "税费", 85), ("reserve", "冻结资金", 115),
            ("proceeds", "模拟卖出净额/预计", 130),
            ("cash_delta", f"成交资金变动 {self.currency}", 158), ("date", "挂单日期", 105),
            ("closed", "结束日期", 105), ("id", "订单识别号", 275)), height=5)
        ttk.Label(self.frame, textvariable=self.notice, wraplength=1040, justify="left").pack(fill="x", pady=(5,0))

    def _button(self, parent, label, command):
        b = ttk.Button(parent, text=label, command=command)
        b.pack(side="left", padx=4, pady=2)
        self.buttons.append(b)
        return b

    def _table(self, parent, cols, height):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        widget = ttk.Treeview(frame, columns=[c[0] for c in cols], show="headings", selectmode="browse", height=height)
        for key, label, width in cols:
            widget.heading(key, text=label)
            widget.column(key, width=width, minwidth=60, stretch=False, anchor="center")
        scroll_y = ttk.Scrollbar(frame, orient="vertical", command=widget.yview)
        scroll_x = ttk.Scrollbar(frame, orient="horizontal", command=widget.xview)
        widget.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)
        scroll_x.pack(side="bottom", fill="x")
        scroll_y.pack(side="right", fill="y")
        widget.pack(side="left", fill="both", expand=True)
        return widget

    @property
    def broker(self):
        return self.workspace.broker

    def set_busy(self, busy):
        for b in self.buttons:
            b.configure(state="disabled" if busy else "normal")

    def _notify(self, message, error=False):
        self.notice.set(message)
        (messagebox.showerror if error else messagebox.showinfo)(
            "模拟交易提示", message, parent=self.workspace.window)

    def _clear_form(self):
        self.symbol.set("")
        self.qty.set("")
        self.price.set("")

    def _resolve(self):
        if self._unresolved_cid is None:
            return True
        cid = self._unresolved_cid
        try:
            previous = self.broker.get_order(cid)
        except Exception:
            self.notice.set("上一次操作结果尚未核实，冻结新挂单。请稍后刷新账本。")
            return False
        self._unresolved_cid = None
        if previous is not None:
            self._clear_form()
            self.notice.set(f"已核实原订单 {cid} 的状态：{STATES.get(previous['status'], previous['status'])}；不要重复挂单。")
        return True

    def refresh(self):
        if self.workspace.busy:
            return
        if not self.workspace.begin():
            return
        try:
            self.refresh_locked()
        except Exception as exc:
            self._notify(f"模拟账本读取失败：{type(exc).__name__}: {exc}", error=True)
        finally:
            self.workspace.end()

    def refresh_locked(self):
        self._resolve()
        cash = self.broker.get_cash_breakdown(self.market)
        self.balance.set(f"账面总资金：{_money(cash['cash'], self.currency)}    "
                         f"可用：{_money(cash['available_cash'], self.currency)}    "
                         f"已冻结：{_money(cash['frozen_cash'], self.currency)}")
        try:
            session = parse_date(self.date.get())
        except ValueError:
            session = None
        positions = self.broker.get_positions(self.market)
        holding_rows = []
        for (_m, symbol), lot in sorted(positions.items()):
            if session is None:
                sellable = "日期无效"
            else:
                try:
                    sellable = _num(self.broker.get_sellable_qty(self.market, symbol, session))
                except Exception:
                    sellable = "待核验"
            reserved = _num(self.broker.get_reserved_qty(self.market, symbol))
            holding_rows.append((symbol, _num(lot["qty"]), sellable, reserved, _num(lot["avg_cost"]), lot["opened_date"]))
        rows = read_order_history(self.broker, self.market)
        current_selection = self.orders_tree.selection()
        for tree in (self.holdings_tree, self.orders_tree):
            for item in tree.get_children():
                tree.delete(item)
        for row in holding_rows:
            self.holdings_tree.insert("", "end", values=row)
        self.orders = {}
        for row in rows:
            cid = row["client_order_id"]
            self.orders[cid] = row
            reserve = row["cash_required"] if row["status"] == "PENDING" and row["side"] == "BUY" else 0
            self.orders_tree.insert("", "end", iid=cid, values=(
                STATES.get(row["status"], row["status"]), row["symbol"], SIDES.get(row["side"], row["side"]),
                _num(row["qty"]), _num(row["reference_price"]), _num(row["fill_price"]),
                _num(row["commission"]), _num(row["stamp_duty"]), _money(reserve, self.currency),
                _money(row["proceeds"], self.currency) if row["side"] == "SELL" else "—",
                _cash_delta(row, self.currency), row["trade_date"], row["closed_date"] or "—", cid))
        if current_selection and current_selection[0] in self.orders:
            self.orders_tree.selection_set(current_selection[0])

    def _refresh_after(self):
        try:
            self.refresh_locked()
        except Exception as exc:
            self._notify(f"操作已返回账本结果；界面刷新失败，请勿重下单，稍后刷新核对。\n{type(exc).__name__}: {exc}", error=True)

    def submit(self, side):
        if not self.workspace.begin():
            return
        try:
            if not self._resolve():
                self._notify("上一次挂单结果尚未核实，禁止重复提交。", error=True)
                return
            m, s, symbol, qty, px, td = parse_order(
                self.market, side, self.symbol.get(), self.qty.get(), self.price.get(), self.date.get())
            # Freeze the intent across the modal nested event loop. The brokerage
            # engine alone computes the slippage, commissions and reservation.
            if not messagebox.askyesno("确认虚拟挂单",
                f"仅模拟，不连接真实证券账户。\n"
                f"{self.label} / {self.currency}  {SIDES[s]} {symbol}\n"
                f"数量：{qty} 股  手工参考价：{px}\n日期：{td}\n"
                "按现有配置计算模拟滑点及费用。提交后冻结资金/可卖持仓，"
                "不会自动成交；还需另行确认模拟成交或撤单。\n"
                "证券代码及参考价由你手工提供，未作真实身份或行情验证。\n"
                "是否确认挂单？", parent=self.workspace.window):
                self.notice.set("已取消确认，未创建模拟订单。")
                return
            cid = "GUI-" + uuid4().hex
            # Preserve this ID until committed state is resolved, even if a
            # readback/exception follows the transactional operation.
            self._unresolved_cid = cid
            try:
                result = self.broker.submit_order(cid, td, m, symbol, s, qty, px, "MANUAL_GUI_SIMULATION")
                self._unresolved_cid = None
            except Exception:
                self._resolve()
                raise
            if result["ok"]:
                # Clearing the inputs rejects queued repeated/rapid clicks after
                # a successful confirmation; new actions require new inputs.
                self._clear_form()
                self.notice.set(f"挂单成功（待成交）：{cid}；"
                                f"模拟价格 {_num(result['fill_price'])} {self.currency}，"
                                f"手续费 {_money(result['commission'], self.currency)}；"
                                + (f"资金已冻结 {_money(result['frozen_cash'], self.currency)}" if s == "BUY"
                                   else f"可卖持仓已冻结 {_num(result['frozen_qty'])} 股") + "。")
            else:
                self._notify(_error(result), error=True)
            self._refresh_after()
        except (ValueError, sqlite3.Error, RuntimeError) as exc:
            self._notify(f"无法处理模拟挂单，请刷新核对，不要盲目重试。\n{exc}", error=True)
        except Exception as exc:
            self._notify(f"模拟挂单异常，请刷新核对订单状态。\n{type(exc).__name__}: {exc}", error=True)
        finally:
            self.workspace.end()

    def close_order(self, cancel):
        if not self.workspace.begin():
            return
        try:
            if not self._resolve():
                self._notify("上一次挂单未核实，请先刷新。", error=True)
                return
            selected = self.orders_tree.selection()
            if len(selected) != 1:
                raise ValueError("请先选择一笔待成交挂单")
            cid = selected[0]
            order = self.broker.get_order(cid)
            if not order or order["market"] != self.market or order["status"] != "PENDING":
                raise ValueError("不是当前市场待成交挂单，请刷新后选择")
            td = parse_date(self.date.get())
            if td < order["trade_date"]:
                raise ValueError("结束日期不能早于原挂单日期")
            verb = "撤单并释放冻结" if cancel else "一次性模拟成交（按原锁定模拟价和费用）"
            if not messagebox.askyesno("确认虚拟订单操作",
                f"仅模拟交易；{self.label} / {self.currency}\n"
                f"{SIDES[order['side']]} {order['symbol']} {_num(order['qty'])} 股\n"
                f"订单：{cid}\n模拟价格：{_num(order['fill_price'])} {self.currency}\n"
                f"日期：{td}\n是否确认{verb}？", parent=self.workspace.window):
                self.notice.set("已取消确认，订单未变更。")
                return
            method = self.broker.cancel_order if cancel else self.broker.fill_order
            result = method(cid, trade_date=td, market=self.market)
            if not result["ok"]:
                self._notify(_error(result), error=True)
            elif cancel:
                self.notice.set(f"已撤单：{cid}；释放冻结资金 {_money(result['released_cash'], self.currency)}，"
                                f"释放冻结持仓 {_num(result['released_qty'])} 股。")
            else:
                amount = result["total_cost"] if order["side"] == "BUY" else result["proceeds"]
                self.notice.set(f"已模拟成交：{cid}；"
                                f"{'扣款' if order['side'] == 'BUY' else '卖出净收入'} {_money(amount, self.currency)}，"
                                f"手续费 {_money(result['commission'], self.currency)}。")
            self._refresh_after()
        except Exception as exc:
            self._notify(f"模拟订单操作异常或无效，请刷新账本确认状态。\n{type(exc).__name__}: {exc}", error=True)
        finally:
            self.workspace.end()


class PaperTradingWindow:
    def __init__(self, owner, user_data, cfg):
        if not simulation_enabled(cfg):
            raise ValueError("模拟交易功能已关闭，或当前配置没有明确的 simulated_only=true 安全标识")
        self.broker = PaperBroker(Path(user_data) / "paper_trading.sqlite3", cfg)
        self.window = tk.Toplevel(owner)
        self.window.title("大侠AI · R4 纸上交易 · 仅虚拟模拟")
        self.window.geometry("1080x725")
        self.window.minsize(900, 650)
        self.busy = False
        self.panels = {}
        try:
            ttk.Label(self.window, text="纸上交易（仅模拟，非实盘）", font=("Microsoft YaHei UI", 16, "bold")).pack(anchor="w", padx=12, pady=(10,3))
            ttk.Label(self.window,
                      text="手工虚拟交易日期与参考价；不接入证券商，不使用观察池信号自动下单，不是真实报价或投资建议。",
                      wraplength=1030, foreground="#955000").pack(anchor="w", padx=12, pady=(0,2))
            ttk.Label(self.window, text=f"本机独立纸上账本：{self.broker.db_path}", wraplength=1030).pack(anchor="w", padx=12, pady=(0,4))
            tabs = ttk.Notebook(self.window)
            tabs.pack(fill="both", expand=True, padx=8, pady=(0,8))
            for market in MARKETS:
                panel = MarketPanel(self, tabs, market)
                self.panels[market] = panel
                tabs.add(panel.frame, text=f"{panel.label}模拟盘 {panel.currency}")
            self.tabs = tabs
            tabs.bind("<<NotebookTabChanged>>", self._tab_changed)
            self.window.protocol("WM_DELETE_WINDOW", self.close)
            for panel in self.panels.values():
                panel.refresh_locked()
        except Exception:
            self.window.destroy()
            raise

    def _tab_changed(self, _event=None):
        if self.busy:
            return
        selected = self.tabs.select()
        for panel in self.panels.values():
            if str(panel.frame) == str(selected):
                panel.refresh()
                break

    def begin(self):
        if self.busy:
            return False
        self.busy = True
        for panel in self.panels.values():
            panel.set_busy(True)
        return True

    def end(self):
        for panel in self.panels.values():
            panel.set_busy(False)
        self.busy = False

    def close(self):
        if not self.busy:
            self.window.destroy()
