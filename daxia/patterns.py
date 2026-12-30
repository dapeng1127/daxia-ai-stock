"""Candlestick pattern recognition for Daxia AI (Round 3 hardened).

Key Round-3 fixes:
  1. `max_close_first_two` strictly equals `max(c1, c2)` (never mixes bar2 open).
  2. `max_high_first_two` strictly equals `max(h1, h2)`.
  3. Basic Bullish Cannon breaks close resistance; Strong Bullish Cannon strictly
     breaks high resistance (`max(h1, h2)`).
  4. Keeps body pullback cap 0.85 and yin low pullback cap 0.90 using exact Decimal
     arithmetic to prevent IEEE-754 boundary false rejections.
  5. Yin volume contraction is scored (`volume_score`), NOT hard-vetoed by default.
  6. Fake-yang guards reject gap-down fake-yang bar1 (when prior bar exists) and
     tiny doji/non-breakout bar3.
  7. `is_annual_structure_broken` enforces 3% buffer (Decimal-exact), confirmed
     annual close only, optional `asof` and `min_bar_date` anti-lookahead/anti-stale
     guards, and fails closed if confirmation metadata is missing.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any
import pandas as pd


def _dec(val: float | int | str) -> Decimal:
    return Decimal(str(val))


def _bar_metrics(row: pd.Series) -> dict[str, float]:
    o = float(row["open"])
    h = float(row["high"])
    l = float(row["low"])
    c = float(row["close"])
    body = c - o
    rng = max(h - l, 0.0)
    upper_shadow = max(h - max(o, c), 0.0)
    lower_shadow = max(min(o, c) - l, 0.0)
    body_pct = abs(body) / o if o > 0 else 0.0
    upper_ratio = (upper_shadow / rng) if rng > 0 else 0.0
    lower_ratio = (lower_shadow / rng) if rng > 0 else 0.0
    return {
        "open": o,
        "high": h,
        "low": l,
        "close": c,
        "body": body,
        "abs_body": abs(body),
        "body_pct": body_pct,
        "upper_ratio": upper_ratio,
        "lower_ratio": lower_ratio,
        "is_yang": c > o,
        "is_yin": c < o,
    }


def _status_for_end_bar(bars: pd.DataFrame, end_idx: int) -> str:
    if "is_confirmed" not in bars.columns:
        return "CONFIRMED"
    return "CONFIRMED" if bool(bars.iloc[end_idx]["is_confirmed"]) else "FORMING"


def detect_red_three_soldiers(bars: pd.DataFrame, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Detect Red Three Soldiers (红三兵) with basic/strong & FORMING/CONFIRMED states."""
    p = cfg["patterns"]["red_three_soldiers"]
    min_body_pct = float(p["min_body_pct"])
    strong_body_pct = float(p["strong_min_body_pct"])
    max_upper = float(p["max_upper_shadow_ratio"])
    strong_upper = float(p["strong_max_upper_shadow_ratio"])
    max_lower = float(p.get("max_lower_shadow_ratio", 1.0))
    req_higher_open = bool(p["require_higher_open"])
    req_higher_low = bool(p["require_higher_low"])

    results: list[dict[str, Any]] = []
    if bars is None or len(bars) < 3:
        return results

    df = bars.sort_values("date").reset_index(drop=True)
    for i in range(2, len(df)):
        m1, m2, m3 = _bar_metrics(df.iloc[i - 2]), _bar_metrics(df.iloc[i - 1]), _bar_metrics(df.iloc[i])
        if not (m1["is_yang"] and m2["is_yang"] and m3["is_yang"]):
            continue
        if not (m1["close"] < m2["close"] < m3["close"]):
            continue
        if min(m1["body_pct"], m2["body_pct"], m3["body_pct"]) < min_body_pct:
            continue
        if max(m1["upper_ratio"], m2["upper_ratio"], m3["upper_ratio"]) > max_upper:
            continue
        if max(m1["lower_ratio"], m2["lower_ratio"], m3["lower_ratio"]) > max_lower:
            continue
        if req_higher_open and not (m1["open"] < m2["open"] < m3["open"]):
            continue
        if req_higher_low and not (m1["low"] < m2["low"] < m3["low"]):
            continue

        is_strong = (
            min(m1["body_pct"], m2["body_pct"], m3["body_pct"]) >= strong_body_pct
            and max(m1["upper_ratio"], m2["upper_ratio"], m3["upper_ratio"]) <= strong_upper
        )
        status = _status_for_end_bar(df, i)
        results.append({
            "pattern": "RED_THREE_SOLDIERS",
            "strength": "STRONG" if is_strong else "BASIC",
            "status": status,
            "is_confirmed": status == "CONFIRMED",
            "start_idx": i - 2,
            "end_idx": i,
            "start_date": pd.Timestamp(df.iloc[i - 2]["date"]).strftime("%Y-%m-%d"),
            "end_date": pd.Timestamp(df.iloc[i]["date"]).strftime("%Y-%m-%d"),
            "support_low": float(min(m1["low"], m2["low"], m3["low"])),
        })
    return results


def detect_bullish_cannon(bars: pd.DataFrame, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Detect Bullish Cannon (多方炮: 阳-阴-阳) with strict resistance & fake-pattern guards."""
    p = cfg["patterns"]["bullish_cannon"]
    min_first_body = float(p["min_first_yang_body_pct"])
    min_second_body = float(p.get("min_second_yang_body_pct", 0.005))
    strong_body = float(p["strong_min_yang_body_pct"])
    reject_fake_yang_first = bool(p.get("reject_fake_yang_first_bar", True))
    max_body_pb = _dec(p.get("yin_max_body_pullback_ratio", 0.85))
    strong_body_pb = _dec(p.get("strong_yin_max_body_pullback_ratio", 0.5))
    max_low_pb = _dec(p.get("yin_max_low_pullback_ratio", 0.90))
    strong_low_pb = _dec(p.get("strong_yin_max_low_pullback_ratio", 0.55))
    min_break_ratio = _dec(p.get("second_yang_min_break_ratio", 1.0))
    req_break_res = bool(p.get("require_break_prior_resistance", True))
    res_mode = str(p.get("resistance_mode", "max_close_first_two"))
    if res_mode not in {"max_close_first_two", "max_high_first_two"}:
        raise ValueError(f"Unsupported resistance_mode: {res_mode!r}. Expected max_close_first_two or max_high_first_two.")
    strong_break_high = bool(p.get("strong_second_yang_break_first_high", True))
    req_vol_contract = bool(p.get("require_volume_contraction_on_yin", False))
    vol_contract_pts = int(p.get("volume_contraction_score", 15))
    vol_expand_pts = int(p.get("volume_expansion_third_bar_score", 5))
    base_pts = int(p.get("base_pattern_score", 60))
    strong_bonus_pts = int(p.get("strong_pattern_bonus_score", 20))

    results: list[dict[str, Any]] = []
    if bars is None or len(bars) < 3:
        return results

    df = bars.sort_values("date").reset_index(drop=True)
    for i in range(2, len(df)):
        m1, m2, m3 = _bar_metrics(df.iloc[i - 2]), _bar_metrics(df.iloc[i - 1]), _bar_metrics(df.iloc[i])
        if not (m1["is_yang"] and m2["is_yin"] and m3["is_yang"]):
            continue
        if m1["body_pct"] < min_first_body or m1["body"] <= 0:
            continue
        # Guard against fake-yang 3rd bar (tiny doji body)
        if m3["body_pct"] < min_second_body:
            continue
        # Guard against gap-down fake-yang 1st bar (close > open yet close <= prev_close)
        if reject_fake_yang_first and i >= 3:
            prev_close = float(df.iloc[i - 3]["close"])
            if m1["close"] <= prev_close:
                continue

        body1_d = _dec(m1["close"]) - _dec(m1["open"])
        body_pullback_d = _dec(m1["close"]) - _dec(m2["close"])
        low_pullback_d = _dec(m1["close"]) - _dec(m2["low"])

        # Exact Decimal comparison avoids float noise at exact 0.85 / 0.90 boundaries
        if body_pullback_d > body1_d * max_body_pb:
            continue
        if low_pullback_d > body1_d * max_low_pb:
            continue

        # Strict resistance definitions:
        close_resistance_d = max(_dec(m1["close"]), _dec(m2["close"]))
        high_resistance_d = max(_dec(m1["high"]), _dec(m2["high"]))
        active_resistance_d = high_resistance_d if res_mode == "max_high_first_two" else close_resistance_d

        m3_close_d = _dec(m3["close"])
        if req_break_res:
            if m3_close_d <= active_resistance_d * min_break_ratio:
                continue
        else:
            if m3_close_d < _dec(m1["close"]) * min_break_ratio:
                continue

        # Volume: scored by default, NOT a hard veto unless explicitly configured
        v1 = float(df.iloc[i - 2].get("volume", 0.0) or 0.0)
        v2 = float(df.iloc[i - 1].get("volume", 0.0) or 0.0)
        v3 = float(df.iloc[i].get("volume", 0.0) or 0.0)
        vol_contracted = (v1 > 0.0 and v2 < v1)
        vol_expanded_3rd = (v2 > 0.0 and v3 > v2)
        if req_vol_contract and not vol_contracted:
            continue

        volume_score = (vol_contract_pts if vol_contracted else 0) + (vol_expand_pts if vol_expanded_3rd else 0)

        # Strong Bullish Cannon strictly requires breaking BOTH-bar HIGH resistance
        breaks_high_res = m3_close_d > high_resistance_d
        is_strong = (
            m1["body_pct"] >= strong_body
            and m3["body_pct"] >= strong_body
            and body_pullback_d <= body1_d * strong_body_pb
            and low_pullback_d <= body1_d * strong_low_pb
            and (breaks_high_res if strong_break_high else True)
        )
        pattern_score = base_pts + (strong_bonus_pts if is_strong else 0) + volume_score
        status = _status_for_end_bar(df, i)
        results.append({
            "pattern": "BULLISH_CANNON",
            "strength": "STRONG" if is_strong else "BASIC",
            "status": status,
            "is_confirmed": status == "CONFIRMED",
            "start_idx": i - 2,
            "end_idx": i,
            "start_date": pd.Timestamp(df.iloc[i - 2]["date"]).strftime("%Y-%m-%d"),
            "end_date": pd.Timestamp(df.iloc[i]["date"]).strftime("%Y-%m-%d"),
            "resistance_mode": res_mode,
            "close_resistance": float(close_resistance_d),
            "high_resistance": float(high_resistance_d),
            "resistance_level": float(active_resistance_d),
            "breaks_high_resistance": bool(breaks_high_res),
            "yin_body_pullback_ratio": round(float(body_pullback_d / body1_d), 4),
            "yin_low_pullback_ratio": round(float(low_pullback_d / body1_d), 4),
            "vol_contracted": bool(vol_contracted),
            "vol_expanded_third_bar": bool(vol_expanded_3rd),
            "volume_score": int(volume_score),
            "pattern_score": int(pattern_score),
            "support_low": float(min(m1["low"], m2["low"])),
        })
    return results


def detect_consecutive_bullish_cannon(
    bars: pd.DataFrame,
    cfg: dict[str, Any],
    confirmed_only: bool = False,
    timeframe: str | None = None,
) -> list[dict[str, Any]]:
    """Detect 2+ consecutive or overlapping Bullish Cannon groups, preserving each group's dates."""
    cp = cfg["patterns"]["consecutive_cannon"]
    min_groups = int(cp["min_groups"])
    max_gap_bars = int(cp["max_gap_bars"])
    allow_overlap = bool(cp["allow_overlap"])

    cannons = detect_bullish_cannon(bars, cfg)
    if confirmed_only:
        cannons = [c for c in cannons if c["is_confirmed"]]
    if len(cannons) < min_groups:
        return []

    chains: list[list[dict[str, Any]]] = []
    current_chain: list[dict[str, Any]] = [cannons[0]]
    for nxt in cannons[1:]:
        prev = current_chain[-1]
        gap = int(nxt["start_idx"]) - int(prev["end_idx"]) - 1
        overlaps = int(nxt["start_idx"]) <= int(prev["end_idx"])
        linked = allow_overlap if overlaps else (gap <= max_gap_bars)
        if linked:
            current_chain.append(nxt)
        else:
            if len(current_chain) >= min_groups:
                chains.append(current_chain)
            current_chain = [nxt]
    if len(current_chain) >= min_groups:
        chains.append(current_chain)

    tf = str(timeframe or (bars["timeframe"].iloc[0] if "timeframe" in bars.columns and len(bars) else "")).upper()
    results: list[dict[str, Any]] = []
    for chain in chains:
        all_confirmed = all(g["is_confirmed"] for g in chain)
        any_strong = any(g["strength"] == "STRONG" for g in chain)
        priority = "HIGH_PRIORITY" if tf == "Q" else ("SCARCE_ANNUAL" if tf == "Y" else "NORMAL")
        results.append({
            "pattern": "CONSECUTIVE_BULLISH_CANNON",
            "timeframe": tf or None,
            "priority": priority,
            "group_count": len(chain),
            "strength": "STRONG" if any_strong else "BASIC",
            "status": "CONFIRMED" if all_confirmed else "FORMING",
            "is_confirmed": all_confirmed,
            "start_date": chain[0]["start_date"],
            "end_date": chain[-1]["end_date"],
            "groups": [
                {
                    "start_date": g["start_date"],
                    "end_date": g["end_date"],
                    "strength": g["strength"],
                    "status": g["status"],
                    "pattern_score": g["pattern_score"],
                }
                for g in chain
            ],
        })
    return results


def is_annual_structure_broken(
    annual_bars: pd.DataFrame,
    support_level: float,
    cfg: dict[str, Any],
    asof: str | pd.Timestamp | None = None,
    min_bar_date: str | pd.Timestamp | None = None,
) -> tuple[bool, str]:
    """Check whether a CONFIRMED annual close strictly breaches support minus buffer (default 3%).

    Fails closed (returns False) if confirmation metadata is missing, bar is FORMING,
    bar is not newer than `min_bar_date`, or `support_level` is invalid.
    """
    bcfg = cfg["patterns"]["annual_structure_break"]
    min_break_pct = _dec(bcfg.get("min_break_pct", 0.03))
    req_confirmed = bool(bcfg.get("require_confirmed_annual_close", True))

    if support_level is None or float(support_level) <= 0:
        return False, "invalid_support_level"
    if not isinstance(annual_bars, pd.DataFrame) or annual_bars.empty:
        return False, "no_annual_bars"
    if "close" not in annual_bars.columns or "date" not in annual_bars.columns:
        return False, "missing_required_columns"

    df = annual_bars.copy()
    df["date"] = pd.to_datetime(df["date"])
    if asof is not None:
        df = df[df["date"] <= pd.Timestamp(asof)]
    if "timeframe" in df.columns:
        df = df[df["timeframe"].astype(str).str.upper() == "Y"]
    if min_bar_date is not None:
        df = df[df["date"] > pd.Timestamp(min_bar_date)]
    df = df.sort_values("date").reset_index(drop=True)
    if df.empty:
        return False, "no_eligible_annual_bar"

    if req_confirmed:
        if "is_confirmed" not in df.columns:
            return False, "missing_confirmation_flag"
        mask = df["is_confirmed"].astype(bool)
        if "status" in df.columns:
            mask = mask & (df["status"].astype(str).str.upper() == "CONFIRMED")
        df = df[mask].reset_index(drop=True)
        if df.empty:
            return False, "no_confirmed_annual_bar"

    latest = df.iloc[-1]
    close_d = _dec(float(latest["close"]))
    support_d = _dec(float(support_level))
    threshold_d = support_d * (Decimal("1") - min_break_pct)
    drop_pct = (support_d - close_d) / support_d
    if close_d < threshold_d:
        return True, (
            f"confirmed_annual_close({close_d:.4f})<threshold({threshold_d:.4f})"
            f" [date={pd.Timestamp(latest['date']).strftime('%Y-%m-%d')}, drop={float(drop_pct):.2%}, buffer={float(min_break_pct):.2%}]"
        )
    return False, (
        f"structure_intact [close={close_d:.4f}>=threshold={threshold_d:.4f}, "
        f"drop={float(drop_pct):.2%}, buffer={float(min_break_pct):.2%}]"
    )
