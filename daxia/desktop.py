from __future__ import annotations
import sys, json, threading, shutil, traceback, re
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog
import pandas as pd


def app_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def data_dir():
    import os
    base = Path(os.getenv("LOCALAPPDATA", str(Path.home())))
    p = base / "DaxiaAI"
    p.mkdir(parents=True, exist_ok=True)
    return p


def read_app_version(base, cfg):
    version_file = base / "VERSION"
    if version_file.exists():
        value = version_file.read_text(encoding="utf-8").strip()
        if value:
            return value
    return str(cfg.get("version", "3.5.0"))


def read_build_sha(base):
    """Optional QA build label, not independent proof of EXE identity."""
    try:
        with (base / "BUILD_SHA").open("rb") as fp:
            value = fp.read(43)
        if re.fullmatch(rb"[0-9a-fA-F]{40}(?:\r?\n)?", value):
            return value[:40].decode("ascii").lower()
    except OSError:
        pass
    return None


def display_app_version(base, cfg):
    version = read_app_version(base, cfg)
    sha = read_build_sha(base)
    if sha:
        return f"R4 QA {sha[:7]}（基础版本 V{version}；构建标记）"
    return f"V{version}（构建未识别）"


def main():
    from daxia.scanner import load_config, scan_market
    from daxia.alerts import run_alerts
    from daxia.observer import update_pool, get_pool, export_pool, observation_view
    from daxia.market_data import import_csv as import_market_csv, coverage_report

    base = app_dir()
    cfg_path = base / "config.json"
    cfg = load_config(cfg_path)
    user_data = data_dir()
    (user_data / "exports").mkdir(parents=True, exist_ok=True)
    db = user_data / "market_data.sqlite3"

    # Keep all writable databases and imported files outside Program Files.
    cfg["alerts"]["database"] = str(user_data / "alerts.sqlite3")
    cfg["observation_pool"]["database"] = str(user_data / "observation_pool.sqlite3")
    cfg["fundamentals"]["file"] = str(user_data / "fundamentals.csv")
    version = display_app_version(base, cfg)

    root = tk.Tk()
    root.title(f"大侠AI A股+美股选股系统 {version}（技术面试用版）")
    root.geometry("1180x740")
    root.minsize(960, 620)
    style = ttk.Style()
    style.theme_use("vista" if "vista" in style.theme_names() else "clam")

    top = ttk.Frame(root, padding=12)
    top.pack(fill="x")
    ttk.Label(top, text="大侠AI A股 + 美股选股系统", font=("Microsoft YaHei UI", 18, "bold")).pack(side="left")
    ttk.Label(top, text=f"{version}  A股 + 美股行情与技术面观察工作台", font=("Microsoft YaHei UI", 10)).pack(side="left", padx=18)

    bar = ttk.Frame(root, padding=(12, 0, 12, 8))
    bar.pack(fill="x")
    status_var = tk.StringVar()
    ttk.Label(bar, textvariable=status_var).pack(side="left")

    notebook = ttk.Notebook(root)
    notebook.pack(fill="both", expand=True, padx=12, pady=8)
    cols = ("market", "symbol", "company_name", "name_source", "current_status", "score", "last_seen", "last_close", "reason")
    labels = {"market": "市场", "symbol": "代码", "company_name": "股票名称", "name_source": "名称来源",
              "current_status": "状态", "score": "评分",
              "last_seen": "最近扫描数据日期", "last_close": "最新收盘价", "reason": "未通过条件"}
    widths = {"market": 60, "symbol": 95, "company_name": 170, "name_source": 180,
              "current_status": 110, "score": 60, "last_seen": 135, "last_close": 100, "reason": 240}
    market_pages = {}
    market_trees = {}
    recent_scan_details = {}
    detail_windows = {}
    market_names = {"CN": "A股", "US": "美股"}
    # Batch count limits total work, not request frequency. The provider's
    # established serial pacing and checkpoint behavior are unchanged.
    batch_limits = {"CN": (100, 1000, 300), "US": (25, 100, 100)}
    batch_counts = {}
    batch_labels = {}
    for m, (low, high, default) in batch_limits.items():
        selected = default
        try:
            if db.exists():
                from daxia.market_fetch import _market_update_state
                saved = _market_update_state(str(db), "batch-size:" + m)
                value = int(saved) if saved is not None else default
                if low <= value <= high:
                    selected = value
        except Exception:
            # Preferences never prevent startup of the observation workspace.
            pass
        batch_counts[m] = selected
        batch_labels[m] = tk.StringVar(value=f"每批上限 {selected} 只")

    overview_page = ttk.Frame(notebook, padding=16)
    notebook.add(overview_page, text="双市场总览")
    ttk.Label(overview_page, text="A股与美股运行总览", font=("Microsoft YaHei UI", 16, "bold")).pack(anchor="w", pady=(0, 12))
    overview_vars = {}
    overview_grid = ttk.Frame(overview_page)
    overview_grid.pack(fill="x", anchor="n")
    for idx, (code, label) in enumerate([("CN", "A股"), ("US", "美股")]):
        card = ttk.LabelFrame(overview_grid, text=label, padding=12)
        card.grid(row=0, column=idx, sticky="nsew", padx=6, pady=6)
        overview_grid.columnconfigure(idx, weight=1)
        var = tk.StringVar(value="等待读取数据")
        ttk.Label(card, textvariable=var, justify="left", font=("Microsoft YaHei UI", 11)).pack(anchor="w")
        overview_vars[code] = var
    summary_frame = ttk.LabelFrame(overview_page, text="系统数据概况", padding=12)
    summary_frame.pack(fill="x", padx=6, pady=12)
    overview_summary = tk.StringVar(value="正在读取本地数据……")
    ttk.Label(summary_frame, textvariable=overview_summary, justify="left").pack(anchor="w")
    ttk.Label(overview_page, text="统计来自本机已导入的行情数据库与观察池；未导入的数据不会被当作真实市场数据。", foreground="#666").pack(anchor="w", pady=8)

    for market_code, market_label in market_names.items():
        page = ttk.Frame(notebook, padding=8)
        notebook.add(page, text=market_label)
        page_bar = ttk.Frame(page)
        page_bar.pack(fill="x", pady=(0, 8))
        page_status = tk.StringVar(value=f"{market_label}观察池")
        ttk.Label(page_bar, textvariable=page_status).pack(side="left")
        ttk.Button(page_bar, text=f"更新{market_label}行情", command=lambda m=market_code: update_market_data(m)).pack(side="right", padx=4)
        ttk.Button(page_bar, text=f"{market_label}批量设置", command=lambda m=market_code: set_market_batch_size(m)).pack(side="right", padx=4)
        ttk.Label(page_bar, textvariable=batch_labels[market_code]).pack(side="right", padx=4)
        ttk.Button(page_bar, text=f"发现{market_label}股票", command=lambda m=market_code: discover_market(m)).pack(side="right", padx=4)
        # Fundamentals collection is intentionally hidden in the technical-only beta.
        ttk.Button(page_bar, text=f"扫描{market_label}", command=lambda m=market_code: do_scan(m)).pack(side="right", padx=4)
        detail_bar = ttk.Frame(page)
        detail_bar.pack(fill="x", pady=(0, 5))
        ttk.Button(detail_bar, text="查看单股K线 / 入选依据", command=lambda m=market_code: open_stock_detail(m)).pack(side="left")
        ttk.Label(detail_bar, text="双击任意观察股打开详情；未选中时可输入准确股票代码。").pack(side="left", padx=8)
        table_frame = ttk.Frame(page)
        table_frame.pack(fill="both", expand=True)
        tree = ttk.Treeview(table_frame, columns=cols, show="headings")
        for c in cols:
            tree.heading(c, text=labels[c])
            tree.column(c, width=widths[c], anchor="center" if c != "reason" else "w")
        y = ttk.Scrollbar(table_frame, orient="vertical", command=tree.yview)
        x = ttk.Scrollbar(table_frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=y.set, xscrollcommand=x.set)
        x.pack(side="bottom", fill="x")
        y.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        market_pages[market_code] = (page, page_status)
        market_trees[market_code] = tree
        tree.bind("<Double-1>", lambda event, m=market_code: open_stock_detail(m, event))

    # Dedicated fundamentals workspace, separate from the three market watchlists.
    fundamentals_page = ttk.Frame(notebook, padding=8)
    notebook.add(fundamentals_page, text="基本面数据")
    fundamentals_bar = ttk.Frame(fundamentals_page)
    fundamentals_bar.pack(fill="x", pady=(0, 8))
    fundamentals_status = tk.StringVar(value="基本面数据：等待读取")
    ttk.Label(fundamentals_bar, textvariable=fundamentals_status).pack(side="left")
    fundamentals_cols = ("market", "symbol", "report_period", "filing_date", "revenue", "operating_income", "net_income", "operating_cash_flow", "total_debt", "total_assets", "currency")
    fundamentals_labels = {"market":"市场", "symbol":"代码", "report_period":"报告期", "filing_date":"披露日期", "revenue":"营业收入", "operating_income":"营业利润", "net_income":"净利润", "operating_cash_flow":"经营现金流", "total_debt":"总负债", "total_assets":"总资产", "currency":"币种"}
    fundamentals_widths = {"market":65, "symbol":90, "report_period":90, "filing_date":100, "revenue":120, "operating_income":120, "net_income":120, "operating_cash_flow":130, "total_debt":120, "total_assets":120, "currency":65}
    fundamentals_frame = ttk.Frame(fundamentals_page)
    fundamentals_frame.pack(fill="both", expand=True)
    fundamentals_tree = ttk.Treeview(fundamentals_frame, columns=fundamentals_cols, show="headings")
    for col in fundamentals_cols:
        fundamentals_tree.heading(col, text=fundamentals_labels[col])
        fundamentals_tree.column(col, width=fundamentals_widths[col], anchor="center")
    fundamentals_y = ttk.Scrollbar(fundamentals_frame, orient="vertical", command=fundamentals_tree.yview)
    fundamentals_x = ttk.Scrollbar(fundamentals_page, orient="horizontal", command=fundamentals_tree.xview)
    fundamentals_tree.configure(yscrollcommand=fundamentals_y.set, xscrollcommand=fundamentals_x.set)
    fundamentals_tree.pack(side="left", fill="both", expand=True)
    fundamentals_y.pack(side="right", fill="y")
    fundamentals_x.pack(fill="x")
    ttk.Label(fundamentals_page, text="数据文件：fundamentals.csv；数据来源与原始链接保存在文件中。当前自动采集仅接入美股SEC公开申报。", foreground="#666").pack(anchor="w", pady=(6, 0))

    bottom = ttk.Frame(root, padding=12)
    bottom.pack(fill="x")

    def open_stock_detail(market, event=None):
        from daxia.stock_detail import StockDetailWindow, normalize_key
        tree = market_trees[market]
        try:
            if event is not None:
                if tree.identify_region(event.x, event.y) not in ("cell", "tree"):
                    return
                iid = tree.identify_row(event.y)
                if not iid:
                    return
            else:
                selection = tree.selection()
                iid = selection[0] if selection else None
            if iid:
                values = tree.item(iid, "values")
                if not values or str(values[0]).upper() != market:
                    return
                symbol = str(values[1])
            else:
                symbol = simpledialog.askstring("单股K线", "输入准确股票代码（A股必须6位，不自动补零）", parent=root)
                if symbol is None: return
            key = normalize_key(market, symbol)
            old = detail_windows.get(key)
            if old is not None and old.window.winfo_exists():
                old.window.destroy()
            detail_windows[key] = StockDetailWindow(root, db, cfg["observation_pool"]["database"], cfg["alerts"]["database"], cfg, *key, recent=recent_scan_details)
        except Exception as exc:
            messagebox.showerror("无法查看单股详情", str(exc))

    def remember_scan(details):
        recent_scan_details.update(details)

    def refresh():
        for item in fundamentals_tree.get_children():
            fundamentals_tree.delete(item)
        fundamentals_path = user_data / "fundamentals.csv"
        if fundamentals_path.exists():
            try:
                fundamentals_df = pd.read_csv(fundamentals_path, encoding="utf-8-sig").fillna("")
                for _, record in fundamentals_df.iterrows():
                    fundamentals_tree.insert("", "end", values=tuple(record.get(col, "") for col in fundamentals_cols))
                fundamentals_status.set(f"基本面数据：{len(fundamentals_df)} 条记录（本地缓存）")
            except Exception as exc:
                fundamentals_status.set(f"基本面数据读取失败：{exc}")
        else:
            fundamentals_status.set("基本面数据：本快速版不要求，可选导入")
        raw_pool = get_pool(cfg["observation_pool"]["database"])
        pool, quarantined = observation_view(raw_pool, str(db))
        for market_code, tree in market_trees.items():
            for item in tree.get_children():
                tree.delete(item)
            subset = pool[pool.market.astype(str).str.upper() == market_code] if not pool.empty else pool
            for _, row in subset.iterrows():
                tree.insert("", "end", values=tuple(row.get(c, "") for c in cols))
            hidden = sum(quarantined["market"].astype(str).str.upper() == market_code)
            market_pages[market_code][1].set(
                f"{market_names[market_code]}当前观察池：{len(subset)} 只；异常历史隔离 {hidden} 条（导出观察档案查看）")
        try:
            coverage = coverage_report(str(db))
            bar_count = int(coverage["bars"].sum()) if not coverage.empty else 0
            symbol_count = len(coverage)
        except Exception:
            coverage = pd.DataFrame()
            bar_count, symbol_count = 0, 0
        for market_code, market_label in market_names.items():
            p = pool[pool.market.astype(str).str.upper() == market_code] if not pool.empty else pool
            c = coverage[coverage.market.astype(str).str.upper() == market_code] if not coverage.empty else coverage
            status_counts = p.current_status.value_counts().to_dict() if not p.empty else {}
            last_date = str(c.last_date.max().date()) if not c.empty and pd.notna(c.last_date.max()) else "暂无"
            overview_vars[market_code].set(
                f"行情股票：{len(c)} 只\n日线记录：{int(c.bars.sum()) if not c.empty else 0} 条\n"
                f"观察池：{len(p)} 只\n技术信号：{status_counts.get('TECHNICAL_SIGNAL', 0)}\n"
                f"接近买入：{status_counts.get('NEAR_BUY', 0)}\n关注：{status_counts.get('WATCH', 0)}\n"
                f"最新行情日期：{last_date}"
            )
        overview_summary.set(
            f"全球行情覆盖：{symbol_count} 只股票 / {bar_count} 条日线\n"
            f"当前观察池：{len(pool)} 只；异常历史隔离 {len(quarantined)} 条\n数据目录：{user_data}"
        )
        status_var.set(
            f"当前观察池 {len(pool)} 只 | 异常历史隔离 {len(quarantined)} 条 | 行情覆盖 {symbol_count} 只股票 / {bar_count} 条日线 | 数据目录：{user_data}"
        )

    def do_scan(market_code=None, offline=False):
        def worker():
            try:
                if not db.exists():
                    raise RuntimeError("本地行情数据库尚未建立。请先进入A股或美股页面，点击“发现股票”，再点击“更新行情”。")
                from daxia.market_fetch import _symbols
                available = _symbols(str(db))
                if market_code and not any(m == market_code for m, _, _ in available):
                    label = market_names.get(market_code, market_code)
                    raise RuntimeError(f"{label}股票名单为空。请先点击“发现{label}股票”，再更新行情。")
                # Both scan modes operate only on the local SQLite cache. Offline mode
                # deliberately never calls discovery or market-data providers.
                results = scan_market(str(db), cfg, market_filter=market_code)
                if results.empty:
                    raise RuntimeError("当前市场没有满足扫描最低数据要求的股票。请先点击“更新行情”，确认已有至少100个交易日的有效日线后再扫描。")
                candidates, _events, _email = run_alerts(results, cfg)
                changes = update_pool(candidates, cfg["observation_pool"]["database"], cfg)
                from daxia.stock_detail import capture_candidates
                details = capture_candidates(candidates, cfg, market_code)
                root.after(0, lambda: (remember_scan(details), refresh(), messagebox.showinfo(
                    "离线扫描完成" if offline else "扫描完成",
                    f"扫描 {len(results)} 只；观察候选 {len(candidates)} 条；状态变化 {len(changes)} 条。"
                    + ("\n本次仅使用本机已保存的历史行情，未请求网络数据。" if offline else "")
                )))
            except Exception as exc:
                detail = traceback.format_exc()
                try:
                    log_dir = user_data / "logs"
                    log_dir.mkdir(parents=True, exist_ok=True)
                    log_file = log_dir / "market_scan_error.log"
                    log_file.write_text(detail, encoding="utf-8")
                    msg = f"{type(exc).__name__}: {exc}\n\n详细错误已保存到：\n{log_file}"
                except Exception:
                    msg = f"{type(exc).__name__}: {exc}"
                root.after(0, lambda text=msg: messagebox.showerror("扫描失败", text))
            finally:
                root.after(0, refresh)
        status_var.set("正在使用本地数据库离线扫描……" if offline else "正在使用本地数据库扫描……")
        threading.Thread(target=worker, daemon=True).start()

    def fetch_us_fundamentals():
        email = simpledialog.askstring("SEC数据访问联系信息", "请输入公司/项目联系邮箱（SEC公开数据访问要求）：", parent=root)
        if not email:
            return
        def worker():
            try:
                from daxia.fundamentals_fetch import fetch_us_fundamentals as fetcher
                root.after(0, lambda: status_var.set("正在从SEC公开申报采集美股基本面……"))
                result = fetcher(str(db), str(user_data / "fundamentals.csv"), contact_email=email)
                def done():
                    refresh()
                    detail = result["message"]
                    if result.get("errors"):
                        detail += "\n\n异常示例：\n" + "\n".join(result["errors"][:8])
                    messagebox.showinfo("美股基本面采集完成", detail)
                root.after(0, done)
            except Exception as exc:
                root.after(0, lambda msg=str(exc): messagebox.showerror("美股基本面采集失败", msg))
            finally:
                root.after(0, refresh)
        threading.Thread(target=worker, daemon=True).start()

    def discover_market(market_code):
        def worker():
            try:
                from daxia.market_fetch import discover_and_register_symbols
                root.after(0, lambda: status_var.set(f"正在从公开名单发现{market_names[market_code]}股票……"))
                result = discover_and_register_symbols(str(db), market_code)
                root.after(0, lambda: (refresh(), messagebox.showinfo("股票名单发现完成", result["message"])))
            except Exception as exc:
                detail = traceback.format_exc()
                try:
                    log_dir = user_data / "logs"
                    log_dir.mkdir(parents=True, exist_ok=True)
                    log_file = log_dir / "market_discovery_error.log"
                    log_file.write_text(detail, encoding="utf-8")
                    msg = f"{type(exc).__name__}: {exc}\n\n详细错误已保存到：\n{log_file}"
                except Exception:
                    msg = f"{type(exc).__name__}: {exc}\n\n无法写入错误日志。"
                root.after(0, lambda text=msg: messagebox.showerror("股票名单发现失败", text))
            finally:
                root.after(0, refresh)
        threading.Thread(target=worker, daemon=True).start()

    market_update_lock = threading.Lock()

    def set_market_batch_size(market_code):
        if market_update_lock.locked():
            messagebox.showinfo("行情更新中", "当前批次正在运行，请完成后再修改批量设置。")
            return
        low, high, default = batch_limits[market_code]
        prompt = (f"每批更新数量（{low}–{high}只）\n"
                  "数量越大耗时越长；保持原供应商请求间隔，下一次从未完成位置继续。")
        if market_code == "US":
            prompt += "\n美股真实限流恢复尚待确认，暂保持小批量上限。"
        selected = simpledialog.askinteger("行情批量设置", prompt, initialvalue=batch_counts[market_code],
                                           minvalue=low, maxvalue=high, parent=root)
        if selected is None:
            return
        if not isinstance(selected, int) or isinstance(selected, bool) or not low <= selected <= high:
            messagebox.showerror("批量设置无效", f"请输入 {low}–{high} 之间的整数。")
            return
        batch_counts[market_code] = selected
        batch_labels[market_code].set(f"每批上限 {selected} 只")
        try:
            from daxia.market_fetch import _market_update_state
            _market_update_state(str(db), "batch-size:" + market_code, selected)
        except Exception:
            messagebox.showinfo("批量设置", "本次会话已修改；偏好未写入，重启后可能恢复默认。")

    def update_market_data(market_code=None):
        if not market_update_lock.acquire(blocking=False):
            messagebox.showinfo("行情更新中", "已有行情更新任务，请等待当前批次结束。")
            return
        # Read selection on the UI thread before starting an independent worker.
        batch_size = batch_counts.get(market_code, 100)
        def worker():
            try:
                from daxia.market_fetch import update_existing_symbols, _symbols
                known = _symbols(str(db)) if db.exists() else []
                if market_code and not any(m == market_code for m, _, _ in known):
                    label = market_names.get(market_code, market_code)
                    raise RuntimeError(f"{label}股票名单为空。请先点击“发现{label}股票”，再更新行情。")
                if not known:
                    raise RuntimeError("股票名单为空。请先在A股或美股页面点击“发现股票”。")
                root.after(0, lambda: status_var.set("正在更新所选市场行情……"))
                def report_progress(progress):
                    current = progress.get("current", 0)
                    total = progress.get("total", 0)
                    succeeded = progress.get("updated_symbols", 0)
                    failed = progress.get("failed_symbols", 0)
                    rows = progress.get("rows_inserted", 0) + progress.get("rows_replaced", 0)
                    text = (
                        f"正在更新{market_names.get(market_code, '市场')}行情："
                        f"{current}/{total} 只 | 成功 {succeeded} | 失败 {failed} | "
                        f"已写入/修正 {rows} 条日线"
                    )
                    root.after(0, lambda value=text: status_var.set(value))
                result = update_existing_symbols(
                    str(db), market_filter=market_code, progress_callback=report_progress,
                    max_symbols=batch_size, resume_batch=market_code is not None
                )
                def done():
                    refresh()
                    from daxia.market_fetch import market_data_health
                    health = market_data_health(str(db), market_code or "CN")
                    errors = result.get("errors", [])
                    detail = result.get("message", "") + (
                        f"\n\n本地数据覆盖：累计可更新登记 {health['listed_symbols']} 只（含历史名单）；"
                        f"代码冲突/非6位隔离 {health['identity_excluded_symbols']} 只；"
                        f"已有行情 {health['symbols_with_data']} 只；"
                        f"达到 {health['minimum_bars']} 个交易日 {health['symbols_with_minimum_history']} 只；"
                        f"无行情 {health['symbols_without_data']} 只；"
                        f"日线合计 {health['total_daily_bars']} 条；"
                        f"最新日期 {health['latest_date'] or '暂无'}。"
                    )
                    if market_code:
                        detail += f"\n\n本批设置上限 {batch_size} 只；下次从本市场未完成位置继续，完成一轮后重新增量更新。"
                    if not result.get("updated_symbols") and not errors and not result.get("paused"):
                        detail += "\n\n注意：本次没有新增或修正任何行情记录，请检查股票名单、数据源连通性和返回数据。"
                    if errors:
                        detail += "\n\n部分异常（最多显示前10项）：\n" + "\n".join(errors[:10])
                    title = "市场行情更新暂停" if result.get("paused") else "市场行情更新完成"
                    messagebox.showinfo(title, detail)
                root.after(0, done)
            except Exception as exc:
                root.after(0, lambda msg=str(exc): messagebox.showerror("行情更新失败", msg))
            finally:
                market_update_lock.release()
                root.after(0, refresh)
        try:
            threading.Thread(target=worker, daemon=True).start()
        except Exception:
            market_update_lock.release()
            raise

    def import_csv():
        path = filedialog.askopenfilename(
            title="选择标准化行情CSV",
            filetypes=[("CSV文件", "*.csv"), ("所有文件", "*.*")]
        )
        if not path:
            return
        try:
            stats, rejected = import_market_csv(path, str(db))
            if not stats["received"]:
                raise RuntimeError("所选CSV没有数据行，只有表头。请下载并填写行情数据，不能直接导入空模板。")
            if not stats["inserted"] and not stats["replaced"]:
                detail = f"收到 {stats['received']} 行，全部 {stats['rejected']} 行未通过校验。"
                if not rejected.empty:
                    rejected_path = user_data / "exports" / "行情导入拒绝记录.csv"
                    rejected.to_csv(rejected_path, index=False, encoding="utf-8-sig")
                    detail += f"\n拒绝原因已导出：{rejected_path}"
                raise RuntimeError(detail)
            rejected_note = ""
            if not rejected.empty:
                rejected_path = user_data / "exports" / "行情导入拒绝记录.csv"
                rejected.to_csv(rejected_path, index=False, encoding="utf-8-sig")
                rejected_note = f"\n拒绝记录：{rejected_path}"
            messagebox.showinfo(
                "导入完成",
                f"收到 {stats['received']} 行\n新增 {stats['inserted']} 行\n更新 {stats['replaced']} 行\n拒绝 {stats['rejected']} 行{rejected_note}"
            )
            refresh()
        except Exception as exc:
            messagebox.showerror("导入失败", str(exc))

    def import_fundamentals():
        path = filedialog.askopenfilename(
            title="选择基本面数据CSV",
            filetypes=[("CSV文件", "*.csv"), ("所有文件", "*.*")]
        )
        if not path:
            return
        try:
            frame = pd.read_csv(path, encoding="utf-8-sig")
            frame.columns = [str(c).strip().lower() for c in frame.columns]
            required = ["market", "symbol", "report_period", "filing_date", "revenue",
                        "operating_income", "net_income", "operating_cash_flow"]
            missing = [c for c in required if c not in frame.columns]
            if missing:
                raise ValueError(f"基本面CSV缺少字段：{', '.join(missing)}")
            if frame.empty:
                raise ValueError("所选基本面CSV只有表头，没有财报记录。请填写真实财报数据后再导入。")
            frame["filing_date"] = pd.to_datetime(frame["filing_date"], errors="coerce")
            if frame["filing_date"].isna().any():
                raise ValueError("存在无效的 filing_date（财报实际披露日期），请修正后重试。")
            target = Path(cfg["fundamentals"]["file"])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            messagebox.showinfo("导入完成", f"基本面数据已导入 {len(frame)} 条。\n保存位置：{target}")
            refresh()
        except Exception as exc:
            messagebox.showerror("导入失败", str(exc))

    def export_data():
        _pool, _history = export_pool(cfg["observation_pool"]["database"], user_data / "exports",
                                      market_db_path=str(db))
        messagebox.showinfo("导出完成", f"观察池和历史记录已导出到：{user_data / 'exports'}\n"
                           "异常历史见 identity_quarantine_ARCHIVE_ONLY.csv。RAW_ARCHIVE_ONLY 文件保留原记录，仅供核验，不是有效信号。")

    # Paper trading is opened lazily and uses its own SQLite file.  It never
    # participates in the observation-pool refresh, scans, or provider requests.
    paper_workspace = None

    def open_paper_workspace():
        nonlocal paper_workspace
        try:
            if paper_workspace is not None and paper_workspace.window.winfo_exists():
                paper_workspace.window.lift()
                paper_workspace.window.focus_set()
                return
            from daxia.paper_gui import PaperTradingWindow
            paper_workspace = PaperTradingWindow(root, user_data, cfg)
        except Exception as exc:
            messagebox.showerror("无法打开模拟交易", f"{type(exc).__name__}: {exc}")

    ttk.Button(bottom, text="模拟交易（仅虚拟）", command=open_paper_workspace).pack(side="left", padx=4)
    ttk.Button(bottom, text="刷新观察池", command=refresh).pack(side="left", padx=4)
    ttk.Button(bottom, text="导入行情CSV", command=import_csv).pack(side="left", padx=4)
    ttk.Button(bottom, text="导入基本面CSV", command=import_fundamentals).pack(side="left", padx=4)
    ttk.Button(bottom, text="在线扫描", command=do_scan).pack(side="left", padx=4)
    ttk.Button(bottom, text="离线扫描（仅本地数据）", command=lambda: do_scan(offline=True)).pack(side="left", padx=4)
    ttk.Button(bottom, text="导出观察档案", command=export_data).pack(side="left", padx=4)
    ttk.Button(bottom, text="退出", command=root.destroy).pack(side="right", padx=4)

    refresh()
    if not db.exists():
        messagebox.showinfo(
            "首次使用提示",
            "欢迎使用大侠AI A股+美股技术面快速试用版。\n\n"
            "1. 先点击对应市场的“发现股票”建立名单。\n"
            "2. 点击“更新行情”获取历史日线；首次更新可能较慢。\n"
            "3. 积累至少100个交易日后运行技术面扫描。\n\n"
            "本版本暂只提供A股与美股两个市场，不包含港股。无需基本面文件。美股成交额可能使用收盘价×成交量估算，并明确标记估算口径。所有技术信号仅供研究观察，不是买卖指令。"
        )
    root.mainloop()


if __name__ == "__main__":
    main()
