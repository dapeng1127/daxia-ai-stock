"""Acceptance Test 5: Weekly / Monthly / Quarterly / Yearly signal consistency."""
import json, sys
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia.kiss_points import compute_kiss_points
from daxia.multi_timeframe import resample_timeframe

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def test_weekly_monthly_quarterly_yearly_consistency():
    dates = pd.bdate_range("2018-01-02", "2026-12-29")
    rows = []
    price = 10.0
    for i, d in enumerate(dates):
        drift = -0.005 if (i % 150) < 50 else 0.006
        o = price
        c = max(2.0, o * (1.0 + drift))
        rows.append({"date": d, "open": o, "high": max(o, c) * 1.01, "low": min(o, c) * 0.99, "close": c, "volume": 100000.0})
        price = c
    daily = pd.DataFrame(rows)

    asof = pd.Timestamp("2026-06-15")
    for tf in ("W", "M", "Q", "Y"):
        bars = resample_timeframe(daily, tf, asof=asof, cfg=CFG)
        kp = compute_kiss_points(bars, CFG)
        # Invariant 1: No unconfirmed bar may EVER be KISS_CONFIRMED or buy candidate
        unconf = kp[~kp["kp_bar_confirmed"]]
        assert not (unconf["kp_state"] == "KISS_CONFIRMED").any(), f"{tf}: unconfirmed KISS_CONFIRMED!"
        assert not unconf["kp_is_buy_candidate"].any(), f"{tf}: unconfirmed buy candidate!"
        # Invariant 2: Total volume across resampled bars equals filtered daily volume
        filtered_daily_vol = float(daily.loc[daily["date"] <= asof, "volume"].sum())
        assert abs(float(bars["volume"].sum()) - filtered_daily_vol) < 1e-6, f"{tf}: volume conservation violated!"
    print("PASS: test_weekly_monthly_quarterly_yearly_consistency")


if __name__ == "__main__":
    test_weekly_monthly_quarterly_yearly_consistency()
