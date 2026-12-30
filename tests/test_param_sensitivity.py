"""Acceptance Test 1: Parameter Sensitivity (prevent overfitting / signal explosion)."""
import copy, json, sys
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia.kiss_points import compute_kiss_points
from daxia.multi_timeframe import resample_timeframe

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def _make_wave_daily():
    dates = pd.bdate_range("2022-01-03", "2026-12-29")
    rows = []
    price = 20.0
    for i, d in enumerate(dates):
        phase = i % 120
        drift = -0.012 if phase < 45 else (0.008 if phase < 55 else (0.014 if phase < 95 else -0.006))
        o = price
        c = max(2.0, o * (1.0 + drift))
        rows.append({"date": d, "open": o, "high": max(o, c) * 1.015, "low": min(o, c) * 0.985, "close": c, "volume": 100000.0})
        price = c
    return pd.DataFrame(rows)


def test_lwr_and_distance_sensitivity():
    daily = _make_wave_daily()
    weekly = resample_timeframe(daily, "W", asof="2026-12-29", cfg=CFG)
    wc = weekly[weekly["is_confirmed"]].copy().reset_index(drop=True)

    counts = {}
    for lwr_n in (9, 12, 14, 16, 18):
        c = copy.deepcopy(CFG)
        c["kiss_points"]["lwr"]["n"] = lwr_n
        kp = compute_kiss_points(wc, c)
        counts[f"lwr_n={lwr_n}"] = int(kp["kp_is_buy_candidate"].sum())

    # Verify no wild explosion across nearby parameters around (14,3,3)
    base_cnt = counts["lwr_n=14"]
    for k in ("lwr_n=12", "lwr_n=16"):
        assert abs(counts[k] - base_cnt) <= max(5, int(base_cnt * 0.5)), f"Sensitive jump: {counts}"

    # Verify distance threshold monotonicity
    dist_counts = []
    for dist in (8.0, 12.0, 16.0):
        c = copy.deepcopy(CFG)
        c["kiss_points"]["max_distance"] = dist
        kp = compute_kiss_points(wc, c)
        dist_counts.append(int(kp["kp_is_buy_candidate"].sum()))
    assert dist_counts[0] <= dist_counts[1] <= dist_counts[2], f"Non-monotonic distance: {dist_counts}"
    print(f"PASS: test_lwr_and_distance_sensitivity (lwr_counts={counts}, dist_counts={dist_counts})")


if __name__ == "__main__":
    test_lwr_and_distance_sensitivity()
