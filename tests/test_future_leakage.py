"""Acceptance Test 3: Strict future data leakage (look-ahead) check across D/W/M/Q/Y."""
import json, sys
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia.kiss_points import compute_kiss_points
from daxia.multi_timeframe import resample_timeframe
from daxia.patterns import detect_bullish_cannon, detect_red_three_soldiers

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def test_no_future_leakage_end_to_end():
    dates = pd.bdate_range("2022-01-03", "2026-12-29")
    price = 15.0
    rows = []
    for i, d in enumerate(dates):
        drift = -0.008 if (i % 80) < 30 else 0.009
        o = price
        c = max(2.0, o * (1.0 + drift))
        rows.append({"date": d, "open": o, "high": max(o, c) * 1.01, "low": min(o, c) * 0.99, "close": c, "volume": 100000.0})
        price = c
    daily = pd.DataFrame(rows)
    asof = pd.Timestamp("2025-12-31")

    # Mutate ALL data strictly after `asof`
    mutated = daily.copy()
    mutated.loc[mutated["date"] > asof, ["open", "high", "low", "close"]] *= 10.0

    for tf in ("D", "W", "M", "Q", "Y"):
        b1 = resample_timeframe(daily, tf, asof=asof, cfg=CFG)
        b2 = resample_timeframe(mutated, tf, asof=asof, cfg=CFG)
        pd.testing.assert_frame_equal(b1, b2)

        k1 = compute_kiss_points(b1, CFG)
        k2 = compute_kiss_points(b2, CFG)
        pd.testing.assert_frame_equal(k1, k2)

        assert detect_red_three_soldiers(b1, CFG) == detect_red_three_soldiers(b2, CFG)
        assert detect_bullish_cannon(b1, CFG) == detect_bullish_cannon(b2, CFG)
    print("PASS: test_no_future_leakage_end_to_end")


if __name__ == "__main__":
    test_no_future_leakage_end_to_end()
