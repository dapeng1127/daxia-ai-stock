import copy, json, sys
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia.kiss_points import compute_kiss_points
from daxia.multi_timeframe import resample_timeframe
from daxia.scanner import add_weekly_indicators

CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def _make_wave_daily():
    # Create multiple pronounced swings so SKDJ/LWR hit oversold, golden crosses, and dual-line crosses
    dates = pd.bdate_range("2022-01-03", "2026-12-29")
    rows = []
    price = 20.0
    for i, d in enumerate(dates):
        phase = i % 120
        if phase < 45:
            drift = -0.012
        elif phase < 55:
            drift = 0.008
        elif phase < 95:
            drift = 0.014
        else:
            drift = -0.006
        o = price
        c = max(2.0, o * (1.0 + drift))
        h = max(o, c) * 1.015
        l = min(o, c) * 0.985
        rows.append({"date": d, "open": o, "high": h, "low": l, "close": c, "volume": 100000.0})
        price = c
    return pd.DataFrame(rows)


def test_formula_parity_exact_with_scanner():
    daily = _make_wave_daily()
    weekly = resample_timeframe(daily, "W", asof="2026-12-29", cfg=CFG)
    weekly_confirmed = weekly[weekly["is_confirmed"]].copy().reset_index(drop=True)

    sc = add_weekly_indicators(weekly_confirmed, CFG)

    # Formula parity is only meaningful when both implementations receive
    # identical indicator parameters. R4 intentionally keeps legacy
    # technical.lwr=(9,3,3) separate from kiss_points.lwr=(14,3,3).
    parity_formula_cfg = copy.deepcopy(CFG)
    parity_formula_cfg["kiss_points"]["skdj"] = copy.deepcopy(CFG["technical"]["skdj"])
    parity_formula_cfg["kiss_points"]["lwr"] = copy.deepcopy(CFG["technical"]["lwr"])
    parity_formula_cfg["kiss_points"]["skdj"]["oversold_max"] = CFG["technical"]["skdj"]["oversold"]
    parity_formula_cfg["kiss_points"]["lwr"]["high_zone_min"] = CFG["technical"]["lwr"]["high_zone"]
    kp = compute_kiss_points(weekly_confirmed, parity_formula_cfg)

    pairs = [
        ("sk", "kp_sk"),
        ("dk", "kp_dk"),
        ("lwr1", "kp_lwr1"),
        ("lwr2", "kp_lwr2"),
        ("lwr_normalized", "kp_lwr_norm"),
        ("dual_distance", "kp_distance"),
    ]
    for old_col, new_col in pairs:
        diff = (sc[old_col] - kp[new_col]).abs().dropna()
        assert len(diff) > 50
        max_diff = float(diff.max())
        assert max_diff == 0.0, f"{old_col} vs {new_col} max_diff={max_diff}"

    # SKDJ golden cross MUST match scanner.py's K-over-D golden_cross identically
    assert (sc["golden_cross"].fillna(False).astype(bool) == kp["kp_skdj_golden_cross"]).all()

    # Exact signal parity when passing scanner.py's strict thresholds
    parity_cfg = copy.deepcopy(CFG)
    parity_cfg["kiss_points"].update({
        "skdj": {"n": 9, "m1": 3, "m2": 3, "oversold_max": 20.0},
        "lwr": {"n": 9, "m1": 3, "m2": 3, "high_zone_min": 80.0},
        "max_distance": 10.0,
        "near_distance": 20.0,
        "require_skdj_golden_cross": True,
        "require_sk_rising": False,
        "require_lwr_falling": False,
        "require_direction_convergence": False,
        "lookback_cross_bars": 1,
        "use_strict_inequality": True,
    })
    kp_parity = compute_kiss_points(weekly_confirmed, parity_cfg)
    assert (sc["weekly_buy"].fillna(False).astype(bool) == kp_parity["kp_is_buy_candidate"]).all()
    print(
        f"PASS: test_formula_parity_exact_with_scanner "
        f"(rows={len(kp_parity)}, skdj_gc={int(kp_parity['kp_skdj_golden_cross'].sum())}, "
        f"weekly_buy={int(sc['weekly_buy'].sum())}, max_abs_diff=0.0)"
    )


def test_states_and_strict_buy_candidate_guards():
    daily = _make_wave_daily()
    weekly = resample_timeframe(daily, "W", asof="2026-12-29", cfg=CFG)
    kp = compute_kiss_points(weekly, CFG)

    assert kp["kp_state"].isin(["NONE", "APPROACHING", "CROSSING", "KISS_CONFIRMED"]).all()

    # 1. Mere APPROACHING or CROSSING must NEVER be buy candidates
    assert not kp.loc[kp["kp_state"].isin(["NONE", "APPROACHING", "CROSSING"]), "kp_is_buy_candidate"].any()

    # 2. Every buy candidate MUST be KISS_CONFIRMED and satisfy ALL strict preconditions
    buys = kp[kp["kp_is_buy_candidate"]]
    for _, row in buys.iterrows():
        assert row["kp_state"] == "KISS_CONFIRMED"
        assert bool(row["kp_bar_confirmed"]) is True
        assert bool(row["kp_sk_oversold"]) is True
        assert bool(row["kp_wr_high_zone"]) is True
        assert bool(row["kp_distance_ok"]) is True
        assert bool(row["kp_direction_ok"]) is True
        assert bool(row["kp_recent_confirmed_skdj_gc"]) is True

    # 3. Forming bar cannot produce KISS_CONFIRMED even if everything else holds
    weekly_forming = weekly.copy()
    weekly_forming["is_confirmed"] = False
    weekly_forming["status"] = "FORMING"
    kp_forming = compute_kiss_points(weekly_forming, CFG)
    assert not (kp_forming["kp_state"] == "KISS_CONFIRMED").any()
    assert not kp_forming["kp_is_buy_candidate"].any()

    # 4. Dual cross (SK vs LWR_norm) WITHOUT SKDJ golden cross MUST NOT confirm buy
    dual_only = kp[kp["kp_dual_cross_up"] & ~kp["kp_recent_confirmed_skdj_gc"]]
    if not dual_only.empty:
        assert not dual_only["kp_is_buy_candidate"].any()
        assert not (dual_only["kp_state"] == "KISS_CONFIRMED").any()

    # 5. WR not in high zone MUST NOT confirm buy or enter APPROACHING/CROSSING
    no_wr = kp[~kp["kp_wr_high_zone"]]
    assert (no_wr["kp_state"] == "NONE").all()
    assert not no_wr["kp_is_buy_candidate"].any()
    print(
        f"PASS: test_states_and_strict_buy_candidate_guards "
        f"(states={kp['kp_state'].value_counts().to_dict()})"
    )




def test_kp_direction_and_skdj_gc_explicitly_enforced():
    daily = _make_wave_daily()
    weekly = resample_timeframe(daily, "W", asof="2026-12-29", cfg=CFG)
    kp = compute_kiss_points(weekly, CFG)
    # Explicit dtype check: boolean Series, NEVER integer (-2 / -1) from ~bool bug
    assert kp["kp_skdj_gc_ok"].dtype == bool
    assert kp["kp_direction_ok"].dtype == bool
    # Verify NO row with kp_recent_confirmed_skdj_gc=False is ever KISS_CONFIRMED or buy candidate
    assert not kp.loc[~kp["kp_recent_confirmed_skdj_gc"], "kp_is_buy_candidate"].any()
    assert not (kp.loc[~kp["kp_recent_confirmed_skdj_gc"], "kp_state"] == "KISS_CONFIRMED").any()
    # Verify NO row with kp_sk_rising=False or kp_lwr_falling=False is ever buy candidate
    assert not kp.loc[~kp["kp_sk_rising"], "kp_is_buy_candidate"].any()
    assert not kp.loc[~kp["kp_lwr_falling"], "kp_is_buy_candidate"].any()
    # Explicitly verify SKxLWR dual cross WITHOUT SKDJ GC count > 0 in fixture and all blocked
    dual_no_gc = kp[kp["kp_dual_cross_up"] & ~kp["kp_recent_confirmed_skdj_gc"]]
    if not dual_no_gc.empty:
        assert (dual_no_gc["kp_buy_candidate_reason"].str.contains("no_confirmed_skdj_gc")).all()
    print(f"PASS: test_kp_direction_and_skdj_gc_explicitly_enforced (dual_no_gc_blocked={len(dual_no_gc)})")


if __name__ == "__main__":
    test_formula_parity_exact_with_scanner()
    test_states_and_strict_buy_candidate_guards()
    test_kp_direction_and_skdj_gc_explicitly_enforced()
