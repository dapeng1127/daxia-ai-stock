import copy, json, sys
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia.patterns import (
    detect_bullish_cannon,
    detect_consecutive_bullish_cannon,
    detect_red_three_soldiers,
    is_annual_structure_broken,
)

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def test_red_three_soldiers():
    bars = pd.DataFrame([
        {"date": "2023-12-31", "open": 10.0, "high": 10.6, "low": 9.9,  "close": 10.5, "volume": 1000, "is_confirmed": True},
        {"date": "2024-12-31", "open": 10.4, "high": 11.2, "low": 10.3, "close": 11.1, "volume": 1200, "is_confirmed": True},
        {"date": "2025-12-31", "open": 11.0, "high": 12.0, "low": 10.9, "close": 11.9, "volume": 1500, "is_confirmed": True},
        {"date": "2026-12-31", "open": 11.8, "high": 12.9, "low": 11.7, "close": 12.8, "volume": 1600, "is_confirmed": False},
    ])
    res = detect_red_three_soldiers(bars, CFG)
    assert len(res) == 2
    assert res[0]["strength"] == "STRONG" and res[0]["status"] == "CONFIRMED"
    assert res[1]["status"] == "FORMING"
    print("PASS: test_red_three_soldiers")


def test_bullish_cannon_resistance_modes_and_strength():
    # Bar2 opens at 11.4 (above c1=10.8 & c2=10.6!) to prove max_close_first_two ignores bar2 open.
    bars = pd.DataFrame([
        {"date": "2023-03-31", "open": 10.0, "high": 11.1, "low": 9.9,  "close": 10.8, "volume": 1000, "is_confirmed": True},
        {"date": "2023-06-30", "open": 11.4, "high": 11.5, "low": 10.5, "close": 10.6, "volume": 800,  "is_confirmed": True},
        {"date": "2023-09-30", "open": 10.5, "high": 11.3, "low": 10.4, "close": 11.2, "volume": 1300, "is_confirmed": True},
    ])
    # Under max_close_first_two: close_res = max(10.8, 10.6) = 10.8; high_res = max(11.1, 11.5) = 11.5
    cfg_close = copy.deepcopy(CFG)
    cfg_close["patterns"]["bullish_cannon"]["resistance_mode"] = "max_close_first_two"
    res_close = detect_bullish_cannon(bars, cfg_close)
    assert len(res_close) == 1
    assert res_close[0]["close_resistance"] == 10.8
    assert res_close[0]["high_resistance"] == 11.5
    assert res_close[0]["breaks_high_resistance"] is False
    assert res_close[0]["strength"] == "BASIC"  # broke close_res, did NOT break high_res!

    # Under max_high_first_two: close=11.2 <= 11.5 -> MUST be rejected
    cfg_high = copy.deepcopy(CFG)
    cfg_high["patterns"]["bullish_cannon"]["resistance_mode"] = "max_high_first_two"
    assert detect_bullish_cannon(bars, cfg_high) == []

    # Now make bar3 close at 11.6 > high_res=11.5 -> STRONG under both modes
    bars_strong = bars.copy()
    bars_strong.loc[2, "high"] = 11.7
    bars_strong.loc[2, "close"] = 11.6
    res_strong = detect_bullish_cannon(bars_strong, cfg_close)
    assert len(res_strong) == 1 and res_strong[0]["strength"] == "STRONG"
    assert res_strong[0]["breaks_high_resistance"] is True
    assert len(detect_bullish_cannon(bars_strong, cfg_high)) == 1
    print("PASS: test_bullish_cannon_resistance_modes_and_strength")


def test_bullish_cannon_fakes_pullbacks_and_volume_scoring():
    # 1. Valid consecutive overlapping quarterly cannons
    bars = pd.DataFrame([
        {"date": "2023-03-31", "open": 10.0, "high": 11.0, "low": 9.9,  "close": 10.8, "volume": 1000, "is_confirmed": True},
        {"date": "2023-06-30", "open": 10.8, "high": 10.9, "low": 10.4, "close": 10.5, "volume": 800,  "is_confirmed": True},
        {"date": "2023-09-30", "open": 10.5, "high": 11.6, "low": 10.4, "close": 11.5, "volume": 1300, "is_confirmed": True},
        {"date": "2023-12-31", "open": 11.5, "high": 11.6, "low": 11.0, "close": 11.2, "volume": 900,  "is_confirmed": True},
        {"date": "2024-03-31", "open": 11.2, "high": 12.4, "low": 11.1, "close": 12.2, "volume": 1500, "is_confirmed": True},
    ])
    consec = detect_consecutive_bullish_cannon(bars, CFG, confirmed_only=True, timeframe="Q")
    assert len(consec) == 1 and consec[0]["group_count"] == 2
    assert consec[0]["priority"] == "HIGH_PRIORITY"

    # 2. Exact boundary 0.85 body pullback & 0.90 low pullback accepted; 0.86 / 0.91 rejected
    # bar1: open=10.0, close=11.0 (body=1.0)
    b_exact_ok = pd.DataFrame([
        {"date": "2023-03-31", "open": 10.0, "high": 11.1, "low": 9.9,   "close": 11.0, "volume": 1000, "is_confirmed": True},
        {"date": "2023-06-30", "open": 11.0, "high": 11.05,"low": 10.10, "close": 10.15,"volume": 800,  "is_confirmed": True},
        {"date": "2023-09-30", "open": 10.2, "high": 11.3, "low": 10.15, "close": 11.2, "volume": 1300, "is_confirmed": True},
    ])
    assert len(detect_bullish_cannon(b_exact_ok, CFG)) == 1

    b_body_fail = b_exact_ok.copy()
    b_body_fail.loc[1, "close"] = 10.14  # pullback = 0.86 > 0.85
    assert detect_bullish_cannon(b_body_fail, CFG) == []

    b_low_fail = b_exact_ok.copy()
    b_low_fail.loc[1, "low"] = 10.09  # low pullback = 0.91 > 0.90
    assert detect_bullish_cannon(b_low_fail, CFG) == []

    # 3. Fake breakout: 3rd yang equals or stays below close resistance (10.8)
    fake_brk = pd.DataFrame([
        {"date": "2023-03-31", "open": 10.0, "high": 11.0, "low": 9.9,  "close": 10.8, "volume": 1000, "is_confirmed": True},
        {"date": "2023-06-30", "open": 10.8, "high": 10.9, "low": 10.4, "close": 10.5, "volume": 800,  "is_confirmed": True},
        {"date": "2023-09-30", "open": 10.5, "high": 10.9, "low": 10.4, "close": 10.8, "volume": 1300, "is_confirmed": True},
    ])
    assert detect_bullish_cannon(fake_brk, CFG) == []

    # 4. Fake yang bar 1 (gap down: open=10.0, close=10.8 > open, yet close <= prev_close=11.5)
    fake_y1 = pd.DataFrame([
        {"date": "2022-12-31", "open": 11.0, "high": 11.6, "low": 10.9, "close": 11.5, "volume": 1000, "is_confirmed": True},
        {"date": "2023-03-31", "open": 10.0, "high": 11.0, "low": 9.9,  "close": 10.8, "volume": 1000, "is_confirmed": True},
        {"date": "2023-06-30", "open": 10.8, "high": 10.9, "low": 10.4, "close": 10.5, "volume": 800,  "is_confirmed": True},
        {"date": "2023-09-30", "open": 10.5, "high": 11.6, "low": 10.4, "close": 11.5, "volume": 1300, "is_confirmed": True},
    ])
    assert detect_bullish_cannon(fake_y1, CFG) == []

    # 5. Fake yang bar 3 (tiny doji body < min_second_yang_body_pct)
    fake_y3 = pd.DataFrame([
        {"date": "2023-03-31", "open": 10.0, "high": 11.0, "low": 9.9,   "close": 10.8,  "volume": 1000, "is_confirmed": True},
        {"date": "2023-06-30", "open": 10.8, "high": 10.9, "low": 10.4,  "close": 10.5,  "volume": 800,  "is_confirmed": True},
        {"date": "2023-09-30", "open": 10.85,"high": 10.95,"low": 10.80, "close": 10.86, "volume": 1300, "is_confirmed": True},
    ])
    assert detect_bullish_cannon(fake_y3, CFG) == []

    # 6. Volume contraction is SCORED, NOT hard-vetoed
    vol_high = pd.DataFrame([
        {"date": "2023-03-31", "open": 10.0, "high": 11.0, "low": 9.9,  "close": 10.8, "volume": 1000, "is_confirmed": True},
        {"date": "2023-06-30", "open": 10.8, "high": 10.9, "low": 10.4, "close": 10.5, "volume": 1500, "is_confirmed": True},
        {"date": "2023-09-30", "open": 10.5, "high": 11.6, "low": 10.4, "close": 11.5, "volume": 1800, "is_confirmed": True},
    ])
    vol_low = vol_high.copy()
    vol_low.loc[1, "volume"] = 700
    r_high = detect_bullish_cannon(vol_high, CFG)
    r_low = detect_bullish_cannon(vol_low, CFG)
    assert len(r_high) == 1 and len(r_low) == 1
    assert r_high[0]["vol_contracted"] is False
    assert r_low[0]["vol_contracted"] is True
    assert r_low[0]["pattern_score"] > r_high[0]["pattern_score"]
    print("PASS: test_bullish_cannon_fakes_pullbacks_and_volume_scoring")


def test_annual_structure_break_3pct_boundaries():
    # support=10.0, buffer=3% -> threshold=9.70 (strictly < 9.70 triggers break)
    for drop_close, expected in [
        (9.90, False),  # -1%
        (9.80, False),  # -2%
        (9.70, False),  # -3% exact boundary -> intact
        (9.60, True),   # -4% -> broken
    ]:
        df = pd.DataFrame([{"date": "2026-12-31", "close": drop_close, "is_confirmed": True, "timeframe": "Y", "status": "CONFIRMED"}])
        broken, msg = is_annual_structure_broken(df, 10.0, CFG, min_bar_date="2025-12-31")
        assert broken is expected, f"close={drop_close}: expected {expected}, got {broken} ({msg})"

    # Unconfirmed -4% bar must NOT break
    unconf = pd.DataFrame([{"date": "2026-12-31", "close": 9.60, "is_confirmed": False, "timeframe": "Y", "status": "FORMING"}])
    assert is_annual_structure_broken(unconf, 10.0, CFG, min_bar_date="2025-12-31")[0] is False

    # Missing confirmation column must fail closed
    no_flag = pd.DataFrame([{"date": "2026-12-31", "close": 8.0}])
    assert is_annual_structure_broken(no_flag, 10.0, CFG, min_bar_date="2025-12-31")[0] is False

    # Old confirmed bar (date <= min_bar_date) must NOT break newer lock
    old_bar = pd.DataFrame([{"date": "2024-12-31", "close": 5.0, "is_confirmed": True, "timeframe": "Y", "status": "CONFIRMED"}])
    assert is_annual_structure_broken(old_bar, 10.0, CFG, min_bar_date="2025-12-31")[0] is False
    print("PASS: test_annual_structure_break_3pct_boundaries")


if __name__ == "__main__":
    test_red_three_soldiers()
    test_bullish_cannon_resistance_modes_and_strength()
    test_bullish_cannon_fakes_pullbacks_and_volume_scoring()
    test_annual_structure_break_3pct_boundaries()
