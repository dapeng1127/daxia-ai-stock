"""Acceptance Test 2: Bull / Bear / Sideways synthetic market regime comparison."""
import json, sys
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia.kiss_points import compute_kiss_points
from daxia.multi_timeframe import resample_timeframe

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def _make_regime(mode: str, days: int = 750) -> pd.DataFrame:
    dates = pd.bdate_range("2023-01-02", periods=days)
    price = 20.0
    rows = []
    for i, d in enumerate(dates):
        if mode == "bull":
            drift = 0.004 + (0.003 if (i % 40) < 25 else -0.005)
        elif mode == "bear":
            drift = -0.004 + (0.003 if (i % 40) < 12 else -0.005)
        else:  # sideways
            drift = 0.008 if (i % 30) < 15 else -0.008
        o = price
        c = max(1.0, o * (1.0 + drift))
        rows.append({"date": d, "open": o, "high": max(o, c) * 1.012, "low": min(o, c) * 0.988, "close": c, "volume": 100000.0})
        price = c
    return pd.DataFrame(rows)


def test_regimes_comparison():
    summary = {}
    for mode in ("bull", "bear", "sideways"):
        daily = _make_regime(mode)
        weekly = resample_timeframe(daily, "W", asof=daily["date"].max(), cfg=CFG)
        wc = weekly[weekly["is_confirmed"]].copy().reset_index(drop=True)
        kp = compute_kiss_points(wc, CFG)
        summary[mode] = {
            "weeks": len(wc),
            "skdj_gc": int(kp["kp_skdj_golden_cross"].sum()),
            "approaching": int((kp["kp_state"] == "APPROACHING").sum()),
            "crossing": int((kp["kp_state"] == "CROSSING").sum()),
            "kiss_confirmed": int((kp["kp_state"] == "KISS_CONFIRMED").sum()),
        }
        # In every regime, buy candidates strictly equal KISS_CONFIRMED
        assert int(kp["kp_is_buy_candidate"].sum()) == summary[mode]["kiss_confirmed"]
    print(f"PASS: test_regimes_comparison (summary={summary})")


if __name__ == "__main__":
    test_regimes_comparison()
