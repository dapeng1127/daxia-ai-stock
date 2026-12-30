"""Acceptance Test 4: Adjustment ratio, trading halts & missing bars resilience."""
import json, sys
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia.kiss_points import compute_kiss_points
from daxia.multi_timeframe import resample_timeframe

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def test_missing_bars_and_halts_do_not_crash():
    dates = pd.bdate_range("2024-01-02", "2026-12-29")
    # Simulate a 30-trading-day halt (gap) in the middle
    active = [d for i, d in enumerate(dates) if not (200 <= i < 230)]
    rows = []
    p = 12.0
    for i, d in enumerate(active):
        o = p
        c = p * (1.003 if i % 2 == 0 else 0.998)
        rows.append({"date": d, "open": o, "high": max(o, c) * 1.01, "low": min(o, c) * 0.99, "close": c, "volume": 50000.0})
        p = c
    daily = pd.DataFrame(rows)

    for tf in ("W", "M", "Q", "Y"):
        bars = resample_timeframe(daily, tf, asof="2026-12-29", cfg=CFG)
        assert not bars.empty
        assert bars["close"].notna().all()
        kp = compute_kiss_points(bars, CFG)
        assert kp["kp_state"].isin(["NONE", "APPROACHING", "CROSSING", "KISS_CONFIRMED"]).all()

    # Flat zero-range bars (division by zero in RSV/WR) must yield NONE, never crash
    flat = pd.DataFrame([
        {"date": d, "open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0, "volume": 0.0}
        for d in pd.bdate_range("2025-01-02", periods=100)
    ])
    kp_flat = compute_kiss_points(flat, CFG)
    assert (kp_flat["kp_state"] == "NONE").all()
    assert not kp_flat["kp_is_buy_candidate"].any()
    print("PASS: test_missing_bars_and_halts_do_not_crash")


if __name__ == "__main__":
    test_missing_bars_and_halts_do_not_crash()
