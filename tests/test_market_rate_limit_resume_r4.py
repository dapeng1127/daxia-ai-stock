"""Deterministic engineering tests: synthetic prices and provider doubles only."""
import sys
import os
from contextlib import ExitStack
import tempfile
from pathlib import Path
from unittest.mock import patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from daxia import market_fetch as F, market_data as M


class YFRateLimitError(Exception):
    pass


def seed(db, market, symbols):
    with M.connect(db) as con:
        con.executemany("INSERT INTO symbol_master(market,symbol,active) VALUES(?,?,1)",
                        [(market, symbol) for symbol in symbols])


def prices(market, symbol):
    return pd.DataFrame([dict(date="2026-01-02", market=market, symbol=symbol,
                              open=10, high=11, low=9, close=10.5, volume=1000)])


def batch(db, market="US", size=100, **kwargs):
    return F.update_existing_symbols(str(db), market_filter=market, max_symbols=size,
                                     resume_batch=True, pause_seconds=0, **kwargs)


def test_first_limit_and_persisted_cooldown(tmp):
    db = tmp / "first.sqlite"
    seed(db, "US", [f"F{i:03}" for i in range(100)])
    seed(db, "HK", ["0001"])
    seed(db, "CN", ["600001"])
    called = []
    def limited(market, symbol, start):
        called.append((market, symbol))
        raise YFRateLimitError("Too Many Requests. Rate limited. Try after a while.")
    with patch.object(F, "_fetch_yahoo", limited), patch.object(F.time, "time", return_value=10000), \
         patch.object(F.time, "sleep") as sleep:
        a = batch(db)
        assert (a["symbols"], a["attempted_symbols"], a["deferred_symbols"],
                a["updated_symbols"], a["retried_symbols"], a["failed_symbols"]) == (100, 1, 99, 0, 0, 1)
        assert a["paused"] and a["cooldown_seconds"] == 2700
        assert "限流" in a["message"] and "未检查 99 只" in a["message"]
        assert called == [("US", "F000")]
        sleep.assert_not_called()
        # Fresh connection/new function invocation: persisted state blocks US and
        # HK, even with no in-memory counter and a forced new click.
        for market in ("US", "HK"):
            b = batch(db, market)
            assert b["paused"] and b["attempted_symbols"] == b["failed_symbols"] == 0
            assert b["retried_symbols"] == 0 and b["deferred_symbols"] == b["symbols"]
        assert called == [("US", "F000")]
        with patch.object(F, "_fetch_cn", lambda s, _: prices("CN", s)):
            assert batch(db, "CN")["updated_symbols"] == 1
        assert F._market_update_state(str(db), "cursor:US") is None
    print("PASS 100-symbol screenshot replay: 1 ticker-provider call, 0 retry, 99 deferred; repeat/HK blocked, CN available")


def test_mid_batch_recovery_and_cycle(tmp):
    db = tmp / "mid.sqlite"
    seed(db, "US", ["AA", "BB", "CC", "DD", "EE"])
    calls = []
    def partial(m, s, _):
        calls.append(s)
        if s == "CC":
            raise RuntimeError("HTTP 429 Too Many Requests")
        return prices(m, s)
    with patch.object(F, "_fetch_yahoo", partial), patch.object(F.time, "time", return_value=20000), \
         patch.object(F.time, "sleep"):
        result = batch(db, size=5)
        assert calls == ["AA", "BB", "CC"]
        assert result["attempted_symbols"] == 3 and result["updated_symbols"] == 2
        assert result["deferred_symbols"] == 2 and result["retried_symbols"] == 0
        assert len(M.load_daily(db, "US")) == 2
        assert F._market_update_state(str(db), "cursor:US") == "BB"
        # Directory changes before resume, including earlier symbol.
        seed(db, "US", ["AB", "CD"])
    calls.clear()
    def healthy(m, s, _):
        calls.append(s)
        return prices(m, s)
    with patch.object(F, "_fetch_yahoo", healthy), patch.object(F.time, "time", return_value=22699), \
         patch.object(F.time, "sleep"):
        assert batch(db)["cooldown_seconds"] == 1 and calls == []
    with patch.object(F, "_fetch_yahoo", healthy), patch.object(F.time, "time", return_value=22700), \
         patch.object(F.time, "sleep"):
        assert batch(db, size=2)["updated_symbols"] == 2
        assert calls == ["CC", "CD"]
        assert batch(db, size=2)["updated_symbols"] == 2
        assert calls[-2:] == ["DD", "EE"]
        assert batch(db, size=2)["updated_symbols"] == 2
        assert calls[-2:] == ["AA", "AB"]
        assert len(M.load_daily(db, "US")) == 7
    print("PASS partial commit preserved, cooldown boundary, key-based continuation, full-cycle wrap")


def test_normal_errors_and_offset(tmp):
    db = tmp / "errors.sqlite"
    seed(db, "US", ["A", "B", "C", "D"])
    calls = []
    def normal(m, s, _):
        calls.append(s)
        if s == "A" and calls.count(s) <= 2:
            raise TimeoutError("temporary network failure")
        if s == "B":
            return pd.DataFrame()
        return prices(m, s)
    progress = []
    with patch.object(F, "_fetch_yahoo", normal), patch.object(F.time, "sleep"):
        r = batch(db, size=2, progress_callback=progress.append)
        assert r["retried_symbols"] == 2 and r["failed_symbols"] == 1 and not r["paused"]
        assert calls == ["A", "A", "A", "B"]
        assert [p["symbol"] for p in progress] == ["A", "B"]
        assert batch(db, size=2)["updated_symbols"] == 2 and calls[-2:] == ["C", "D"]
        # Explicit-offset clients remain independent of desktop checkpoint.
        r = F.update_existing_symbols(str(db), market_filter="US", max_symbols=1,
                                     symbol_offset=2, pause_seconds=0)
        assert r["updated_symbols"] == 1 and calls[-1] == "C"
        assert F._market_update_state(str(db), "cursor:US") == "D"
    print("PASS ordinary timeout retry, empty response progress, independent offset contract")

def test_desktop_buttons(tmp):
    from daxia import desktop
    from test_desktop_identity_callbacks_r4 import (buttons, trees, messages, variables,
        Root, Var, Widget, Tree, Button, Style, InlineThread, msg)
    buttons.clear(); trees.clear(); messages.clear(); variables.clear()
    data = tmp / "DaxiaAI"
    data.mkdir()
    db = data / "market_data.sqlite3"
    seed(db, "US", ["AA", "BB", "CC"])
    calls = []
    def limited(m, s, _):
        calls.append(s)
        raise YFRateLimitError("Too Many Requests. Rate limited. Try after a while.")
    with ExitStack() as x:
        x.enter_context(patch.dict(os.environ, {"LOCALAPPDATA": str(tmp)}))
        for n, v in {"Tk": Root, "StringVar": Var}.items():
            x.enter_context(patch.object(desktop.tk, n, v))
        for n in ("Frame", "Notebook", "LabelFrame", "Label", "Scrollbar"):
            x.enter_context(patch.object(desktop.ttk, n, Widget))
        for n, v in {"Treeview": Tree, "Button": Button, "Style": Style}.items():
            x.enter_context(patch.object(desktop.ttk, n, v))
        for name in ("showinfo", "showerror"):
            x.enter_context(patch.object(desktop.messagebox, name, msg))
        x.enter_context(patch.object(desktop.threading, "Thread", InlineThread))
        x.enter_context(patch.object(F, "_fetch_yahoo", limited))
        x.enter_context(patch.object(F.time, "sleep"))
        desktop.main()
        # Hold the first worker before starting it: duplicate clicks must not
        # create a second worker or overlapping provider requests.
        pending = []
        class DeferredThread:
            def __init__(self, target, **_):
                self.target = target
            def start(self):
                pending.append(self.target)
        with patch.object(desktop.threading, "Thread", DeferredThread):
            buttons["更新美股行情"]()
            buttons["更新美股行情"]()
            assert len(pending) == 1 and any(t == "行情更新中" for t, _ in messages)
            pending.pop()()
        buttons["更新美股行情"]()
        popups = [text for title, text in messages if title == "市场行情更新暂停"]
        assert len(popups) == 2 and "实际检查 1 只" in popups[0] and "未检查 2 只" in popups[0]
        assert "实际检查 0 只" in popups[1] and "未检查 3 只" in popups[1]
        assert "没有新增或修正" not in popups[1]
        assert calls == ["AA"]
    print("PASS actual desktop update callbacks with widget doubles, pause dialog and repeat click; no native GUI")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        test_first_limit_and_persisted_cooldown(tmp)
        test_mid_batch_recovery_and_cycle(tmp)
        test_normal_errors_and_offset(tmp)
        test_desktop_buttons(tmp)
    print("PASS R4 deterministic Yahoo throttling/cursor cases (no live network)")
