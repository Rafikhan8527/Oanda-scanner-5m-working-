"""
Candle classification functions — exact port of Pine Script helpers.

Every function in this module corresponds 1:1 to a Pine Script function
in the sandwich.pine indicator. The logic, comparisons, and threshold
checks are identical.

Pine Script reference (line numbers from sandwich.pine):
    f_range          → line 47
    f_body           → line 48
    f_upper_wick     → line 49
    f_lower_wick     → line 50
    f_is_green       → line 51
    f_is_red         → line 52
    f_is_doji        → lines 54-56
    f_is_mom_bull    → lines 58-60
    f_is_mom_bear    → lines 62-64
    f_is_hammer      → lines 67-69
    f_is_shooting_star → lines 72-74
    f_is_strong_bull → lines 85-87
    f_is_strong_bear → lines 89-91
"""

from __future__ import annotations

from models import Candle


# ═══════════════════════════════════════════════════════════
# ━━━ BASIC CANDLE METRICS ━━━
# ═══════════════════════════════════════════════════════════


def f_range(c: Candle) -> float:
    """high - low.  Pine: f_range(i) => high[i] - low[i]"""
    return c.high - c.low


def f_body(c: Candle) -> float:
    """abs(close - open).  Pine: f_body(i) => math.abs(close[i] - open[i])"""
    return abs(c.close - c.open)


def f_upper_wick(c: Candle) -> float:
    """high - max(close, open).  Pine: f_upper_wick(i) => high[i] - math.max(close[i], open[i])"""
    return c.high - max(c.close, c.open)


def f_lower_wick(c: Candle) -> float:
    """min(close, open) - low.  Pine: f_lower_wick(i) => math.min(close[i], open[i]) - low[i]"""
    return min(c.close, c.open) - c.low


def f_is_green(c: Candle) -> bool:
    """close > open.  Pine: f_is_green(i) => close[i] > open[i]"""
    return c.close > c.open


def f_is_red(c: Candle) -> bool:
    """close < open.  Pine: f_is_red(i) => close[i] < open[i]"""
    return c.close < c.open


# ═══════════════════════════════════════════════════════════
# ━━━ CANDLE TYPE CLASSIFICATION ━━━
# ═══════════════════════════════════════════════════════════


def f_is_doji(c: Candle, doji_wick_pct: float) -> bool:
    """
    Doji detection.

    Pine (lines 54-56):
        rng = f_range(i)
        rng > 0 and ((rng - f_body(i)) / rng) * 100 >= doji_wick_pct
    """
    rng = f_range(c)
    if rng <= 0:
        return False
    return ((rng - f_body(c)) / rng) * 100 >= doji_wick_pct


def f_is_mom_bull(c: Candle, momentum_wick_pct: float) -> bool:
    """
    Bullish momentum candle.

    Pine (lines 58-60):
        rng = f_range(i)
        rng > 0 and f_is_green(i) and (f_upper_wick(i) / rng) * 100 < momentum_wick_pct
    """
    rng = f_range(c)
    if rng <= 0:
        return False
    return f_is_green(c) and (f_upper_wick(c) / rng) * 100 < momentum_wick_pct


def f_is_mom_bear(c: Candle, momentum_wick_pct: float) -> bool:
    """
    Bearish momentum candle.

    Pine (lines 62-64):
        rng = f_range(i)
        rng > 0 and f_is_red(i) and (f_lower_wick(i) / rng) * 100 < momentum_wick_pct
    """
    rng = f_range(c)
    if rng <= 0:
        return False
    return f_is_red(c) and (f_lower_wick(c) / rng) * 100 < momentum_wick_pct


def f_is_hammer(
    c: Candle,
    hammer_lower_wick_min: float,
    hammer_upper_wick_max: float,
) -> bool:
    """
    Hammer candle (body color irrelevant).

    Pine (lines 67-69):
        rng = f_range(i)
        rng > 0
            and (f_lower_wick(i) / rng) * 100 >= hammer_lower_wick_min
            and (f_upper_wick(i) / rng) * 100 <= hammer_upper_wick_max
    """
    rng = f_range(c)
    if rng <= 0:
        return False
    lower_pct = (f_lower_wick(c) / rng) * 100
    upper_pct = (f_upper_wick(c) / rng) * 100
    return lower_pct >= hammer_lower_wick_min and upper_pct <= hammer_upper_wick_max


def f_is_shooting_star(
    c: Candle,
    sstar_upper_wick_min: float,
    sstar_lower_wick_max: float,
) -> bool:
    """
    Shooting star candle (body color irrelevant).

    Pine (lines 72-74):
        rng = f_range(i)
        rng > 0
            and (f_upper_wick(i) / rng) * 100 >= sstar_upper_wick_min
            and (f_lower_wick(i) / rng) * 100 <= sstar_lower_wick_max
    """
    rng = f_range(c)
    if rng <= 0:
        return False
    upper_pct = (f_upper_wick(c) / rng) * 100
    lower_pct = (f_lower_wick(c) / rng) * 100
    return upper_pct >= sstar_upper_wick_min and lower_pct <= sstar_lower_wick_max


def f_is_strong_bull(
    c: Candle,
    doji_wick_pct: float,
    c1_max_wick_pct: float,
) -> bool:
    """
    Strong bullish candle (C1 qualification).

    Pine (lines 85-87):
        rng = f_range(i)
        rng > 0
            and f_is_green(i)
            and not f_is_doji(i)
            and (math.max(f_upper_wick(i), f_lower_wick(i)) / rng) * 100 <= c1_max_wick_pct
    """
    rng = f_range(c)
    if rng <= 0:
        return False
    if not f_is_green(c):
        return False
    if f_is_doji(c, doji_wick_pct):
        return False
    max_wick = max(f_upper_wick(c), f_lower_wick(c))
    return (max_wick / rng) * 100 <= c1_max_wick_pct


def f_is_strong_bear(
    c: Candle,
    doji_wick_pct: float,
    c1_max_wick_pct: float,
) -> bool:
    """
    Strong bearish candle (C1 qualification).

    Pine (lines 89-91):
        rng = f_range(i)
        rng > 0
            and f_is_red(i)
            and not f_is_doji(i)
            and (math.max(f_upper_wick(i), f_lower_wick(i)) / rng) * 100 <= c1_max_wick_pct
    """
    rng = f_range(c)
    if rng <= 0:
        return False
    if not f_is_red(c):
        return False
    if f_is_doji(c, doji_wick_pct):
        return False
    max_wick = max(f_upper_wick(c), f_lower_wick(c))
    return (max_wick / rng) * 100 <= c1_max_wick_pct
