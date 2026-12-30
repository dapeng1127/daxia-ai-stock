"""Independent SKDJ & WR kiss-point (对吻点) detection module (Round 3 hardened).

Key Round-3 fixes:
  1. Reuses `daxia.scanner.sma_tdx` and `daxia.scanner.cross_up` directly to guarantee
     exact numerical parity with `scanner.py` (without modifying `scanner.py`).
  2. Strictly separates SKDJ K-line (`kp_sk`), D-line (`kp_dk`), and WR/LWR (`kp_lwr1`,
     `kp_lwr2`, `kp_lwr_norm = 100 - kp_lwr2`).
  3. SKDJ golden cross (`kp_skdj_golden_cross`) is strictly K crossing above D
     (`cross_up(kp_sk, kp_dk)`). Dual-line SK vs LWR_norm crossing is tracked separately
     as `kp_dual_cross_up` / `kp_dual_cross_down` and NEVER substitutes SKDJ golden cross.
  4. WR high-zone (`kp_wr_high_zone`) and SK oversold (`kp_sk_oversold`) are evaluated
     independently.
  5. Distance (`kp_distance`, `kp_distance_delta`, `kp_converging`) and direction turn
     (`kp_sk_rising`, `kp_lwr_falling`) are computed independently.
  6. Three distinct active states: `APPROACHING`, `CROSSING`, `KISS_CONFIRMED` (plus `NONE`).
  7. `kp_is_buy_candidate` is True IFF `kp_state == 'KISS_CONFIRMED'`, which strictly
     requires confirmed bar + confirmed SKDJ golden cross + WR high zone + SK oversold
     + kiss distance + aligned direction.
"""
from __future__ import annotations

from typing import Any
import numpy as np
import pandas as pd

from daxia.scanner import cross_up, sma_tdx


def compute_kiss_points(bars: pd.DataFrame, cfg: dict[str, Any]) -> pd.DataFrame:
    """Compute SKDJ/WR kiss-point series on any timeframe (D/W/M/Q/Y)."""
    kcfg = cfg["kiss_points"]
    scfg = kcfg["skdj"]
    lcfg = kcfg["lwr"]
    max_dist = float(kcfg["max_distance"])
    near_dist = float(kcfg["near_distance"])
    req_skdj_gc = bool(kcfg.get("require_skdj_golden_cross", True))
    req_sk_rising = bool(kcfg.get("require_sk_rising", True))
    req_lwr_falling = bool(kcfg.get("require_lwr_falling", True))
    req_conv = bool(kcfg.get("require_direction_convergence", True))
    lookback_cross = max(1, int(kcfg.get("lookback_cross_bars", 2)))
    strict_ineq = bool(kcfg.get("use_strict_inequality", False))

    if bars is None or bars.empty:
        return pd.DataFrame()

    df = bars.copy().sort_values("date").reset_index(drop=True)

    # Exact formula parity with daxia/scanner.py add_weekly_indicators()
    n_s = int(scfg["n"])
    hh_s = df["high"].rolling(n_s, min_periods=n_s).max()
    ll_s = df["low"].rolling(n_s, min_periods=n_s).min()
    rsv = (df["close"] - ll_s) / (hh_s - ll_s).replace(0, np.nan) * 100.0
    df["kp_sk"] = sma_tdx(rsv, int(scfg["m1"]))
    df["kp_dk"] = sma_tdx(df["kp_sk"], int(scfg["m2"]))

    n_l = int(lcfg["n"])
    hh_l = df["high"].rolling(n_l, min_periods=n_l).max()
    ll_l = df["low"].rolling(n_l, min_periods=n_l).min()
    wr = (hh_l - df["close"]) / (hh_l - ll_l).replace(0, np.nan) * 100.0
    df["kp_lwr1"] = sma_tdx(wr, int(lcfg["m1"]))
    df["kp_lwr2"] = sma_tdx(df["kp_lwr1"], int(lcfg["m2"]))
    df["kp_lwr_norm"] = 100.0 - df["kp_lwr2"]

    # Strictly distinguish SKDJ K-vs-D cross from SK-vs-LWR_norm cross
    df["kp_skdj_golden_cross"] = cross_up(df["kp_sk"], df["kp_dk"]).fillna(False).astype(bool)
    df["kp_skdj_death_cross"] = (
        (df["kp_sk"] < df["kp_dk"]) & (df["kp_sk"].shift(1) >= df["kp_dk"].shift(1))
    ).fillna(False).astype(bool)

    df["kp_dual_cross_up"] = cross_up(df["kp_sk"], df["kp_lwr_norm"]).fillna(False).astype(bool)
    df["kp_dual_cross_down"] = (
        (df["kp_sk"] < df["kp_lwr_norm"]) & (df["kp_sk"].shift(1) >= df["kp_lwr_norm"].shift(1))
    ).fillna(False).astype(bool)

    # Bar confirmation flag (unconfirmed forming bars can never confirm a buy candidate)
    if "is_confirmed" in df.columns:
        bar_confirmed_series = df["is_confirmed"].astype(bool)
    else:
        bar_confirmed_series = pd.Series(True, index=df.index, dtype=bool)
    if "status" in df.columns:
        bar_confirmed_series = bar_confirmed_series & (df["status"].astype(str).str.upper() == "CONFIRMED")
    df["kp_bar_confirmed"] = bar_confirmed_series

    # Only CONFIRMED SKDJ golden crosses qualify within the lookback window
    df["kp_confirmed_skdj_gc"] = df["kp_skdj_golden_cross"] & df["kp_bar_confirmed"]
    df["kp_recent_confirmed_skdj_gc"] = (
        df["kp_confirmed_skdj_gc"].rolling(lookback_cross, min_periods=1).max().astype(bool)
    )

    # Independent zone conditions
    oversold_max = float(scfg["oversold_max"])
    high_zone_min = float(lcfg["high_zone_min"])
    if strict_ineq:
        df["kp_sk_oversold"] = (df["kp_sk"] < oversold_max).fillna(False).astype(bool)
        df["kp_wr_high_zone"] = (df["kp_lwr2"] > high_zone_min).fillna(False).astype(bool)
    else:
        df["kp_sk_oversold"] = (df["kp_sk"] <= oversold_max).fillna(False).astype(bool)
        df["kp_wr_high_zone"] = (df["kp_lwr2"] >= high_zone_min).fillna(False).astype(bool)

    # Independent distance & directional convergence metrics
    df["kp_distance"] = (df["kp_sk"] - df["kp_lwr_norm"]).abs()
    df["kp_prev_distance"] = df["kp_distance"].shift(1)
    df["kp_distance_delta"] = df["kp_distance"] - df["kp_prev_distance"]
    df["kp_converging"] = (df["kp_distance"] <= df["kp_prev_distance"]).fillna(False).astype(bool)
    df["kp_sk_rising"] = (df["kp_sk"] > df["kp_sk"].shift(1)).fillna(False).astype(bool)
    df["kp_lwr_falling"] = (df["kp_lwr2"] < df["kp_lwr2"].shift(1)).fillna(False).astype(bool)

    df["kp_distance_ok"] = (df["kp_distance"] <= max_dist).fillna(False).astype(bool)
    dir_sk = df["kp_sk_rising"] if req_sk_rising else pd.Series(True, index=df.index, dtype=bool)
    dir_lwr = df["kp_lwr_falling"] if req_lwr_falling else pd.Series(True, index=df.index, dtype=bool)
    dir_conv = (df["kp_converging"] | df["kp_dual_cross_up"]) if req_conv else pd.Series(True, index=df.index, dtype=bool)
    df["kp_direction_ok"] = (dir_sk & dir_lwr & dir_conv).astype(bool)
    df["kp_skdj_gc_ok"] = (
        df["kp_recent_confirmed_skdj_gc"].astype(bool)
        if req_skdj_gc
        else pd.Series(True, index=df.index, dtype=bool)
    )

    states: list[str] = []
    confirmed_flags: list[bool] = []
    buy_candidate_flags: list[bool] = []
    reasons: list[str] = []

    for i in range(len(df)):
        dist = df.at[i, "kp_distance"]
        if pd.isna(dist) or pd.isna(df.at[i, "kp_dk"]):
            states.append("NONE")
            confirmed_flags.append(False)
            buy_candidate_flags.append(False)
            reasons.append("insufficient_indicator_history")
            continue

        bar_conf = bool(df.at[i, "kp_bar_confirmed"])
        sk_os = bool(df.at[i, "kp_sk_oversold"])
        wr_hi = bool(df.at[i, "kp_wr_high_zone"])
        zone_ok = sk_os and wr_hi
        dist_ok = bool(df.at[i, "kp_distance_ok"])
        dir_ok = bool(df.at[i, "kp_direction_ok"])
        gc_ok = bool(df.at[i, "kp_skdj_gc_ok"])
        any_cross = bool(
            df.at[i, "kp_skdj_golden_cross"]
            or df.at[i, "kp_dual_cross_up"]
            or df.at[i, "kp_dual_cross_down"]
        )

        unmet: list[str] = []
        if not sk_os:
            unmet.append("sk_not_oversold")
        if not wr_hi:
            unmet.append("wr_not_high_zone")
        if not dist_ok:
            unmet.append("distance_exceeded")
        if not dir_ok:
            unmet.append("direction_not_aligned")
        if not gc_ok:
            unmet.append("no_confirmed_skdj_gc")
        if not bar_conf:
            unmet.append("bar_not_confirmed")

        if zone_ok and dist_ok and dir_ok and gc_ok and bar_conf:
            states.append("KISS_CONFIRMED")
            confirmed_flags.append(True)
            buy_candidate_flags.append(True)
            reasons.append("OK")
        elif zone_ok and (any_cross or dist_ok):
            states.append("CROSSING")
            confirmed_flags.append(False)
            buy_candidate_flags.append(False)
            reasons.append(";".join(unmet))
        elif zone_ok and float(dist) <= near_dist:
            states.append("APPROACHING")
            confirmed_flags.append(False)
            buy_candidate_flags.append(False)
            reasons.append(";".join(unmet))
        else:
            states.append("NONE")
            confirmed_flags.append(False)
            buy_candidate_flags.append(False)
            reasons.append(";".join(unmet))

    df["kp_state"] = states
    df["kp_confirmed"] = confirmed_flags
    df["kp_is_buy_candidate"] = buy_candidate_flags
    df["kp_buy_candidate_reason"] = reasons
    return df
