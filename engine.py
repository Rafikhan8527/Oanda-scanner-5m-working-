"""
Signal detection engine — exact behavioral port of sandwich.pine.

This module contains the core detection logic that mirrors the Pine Script
indicator line-by-line. Every condition, comparison, and control flow path
is preserved identically.

Architecture:
    process_candle() is called once per completed candle. It:
    1. Adds the candle to the state buffer.
    2. Runs standard 3-candle detection   (Pine lines 101, 106).
    3. Runs multi-doji detection          (Pine lines 123-185).
    4. Combines signals with color filter (Pine lines 192-199).
    5. Returns a Signal if one fired, else None.
"""

from __future__ import annotations

import logging
from typing import Optional

from config import AppConfig, PatternConfig
from models import Candle, PatternType, Signal, SignalDirection
from patterns import (
    f_is_green,
    f_is_hammer,
    f_is_mom_bear,
    f_is_mom_bull,
    f_is_red,
    f_is_shooting_star,
    f_is_strong_bear,
    f_is_strong_bull,
)
from state import IndicatorState


logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════
# ━━━ STANDARD 3-CANDLE DETECTION (Pine lines 98-106) ━━━
# ═══════════════════════════════════════════════════════════


def _detect_standard(state: IndicatorState, pcfg: PatternConfig) -> tuple[bool, bool]:
    """
    Standard 3-candle sandwich detection.

    Pine line 101 (bullish):
        barstate.isconfirmed
        and f_is_strong_bull(2)
        and f_is_hammer(1)
        and low[1] >= low[2]
        and f_is_mom_bull(0)
        and close > math.max(high[2], high[1])

    Pine line 106 (bearish):
        barstate.isconfirmed
        and f_is_strong_bear(2)
        and f_is_shooting_star(1)
        and high[1] <= high[2]
        and f_is_mom_bear(0)
        and close < math.min(low[2], low[1])

    Returns
    -------
    tuple[bool, bool]
        (bull_std, bear_std)
    """
    if state.buffer_len < 3:
        return False, False

    c0 = state.bar(0)  # Current bar  (Pine [0])
    c1 = state.bar(1)  # One bar ago  (Pine [1])
    c2 = state.bar(2)  # Two bars ago (Pine [2])

    bull_std = (
        f_is_strong_bull(c2, pcfg.doji_wick_pct, pcfg.c1_max_wick_pct)
        and f_is_hammer(c1, pcfg.hammer_lower_wick_min, pcfg.hammer_upper_wick_max)
        and c1.low >= c2.low
        and f_is_mom_bull(c0, pcfg.momentum_wick_pct)
        and c0.close > max(c2.high, c1.high)
    )

    bear_std = (
        f_is_strong_bear(c2, pcfg.doji_wick_pct, pcfg.c1_max_wick_pct)
        and f_is_shooting_star(c1, pcfg.sstar_upper_wick_min, pcfg.sstar_lower_wick_max)
        and c1.high <= c2.high
        and f_is_mom_bear(c0, pcfg.momentum_wick_pct)
        and c0.close < min(c2.low, c1.low)
    )

    return bull_std, bear_std


# ═══════════════════════════════════════════════════════════
# ━━━ MULTI-DOJI DETECTION (Pine lines 109-185) ━━━
# ═══════════════════════════════════════════════════════════


def _detect_multi_doji(
    state: IndicatorState,
    pcfg: PatternConfig,
    bull_std: bool,
    bear_std: bool,
) -> tuple[bool, bool, int, int]:
    """
    Multi-doji sandwich detection.

    Exact port of Pine lines 113-185.

    Only runs if:
        - enable_multi_doji is True
        - Neither bull_std nor bear_std fired

    Pine variables ported:
        bull_multi, bear_multi  -> return values
        m_c1_idx, m_doji1_idx   -> return values

    Returns
    -------
    tuple[bool, bool, int, int]
        (bull_multi, bear_multi, m_c1_idx, m_doji1_idx)
    """
    # Pine lines 118-121: reset on every bar.
    bull_multi = False
    bear_multi = False
    m_c1_idx = 0
    m_doji1_idx = 0

    # Pine line 123: guard conditions.
    if not pcfg.enable_multi_doji:
        return bull_multi, bear_multi, m_c1_idx, m_doji1_idx
    if bull_std or bear_std:
        return bull_multi, bear_multi, m_c1_idx, m_doji1_idx

    c0 = state.bar(0)

    # Pine line 124: for dc = 2 to max_dojis (inclusive on both ends).
    for dc in range(2, pcfg.max_dojis + 1):
        # Pine line 125-126: early exit if signal already found.
        if bull_multi or bear_multi:
            break

        c1i = dc + 1  # C1 lookback index
        d1i = dc      # First doji lookback index

        # Ensure we have enough candles in the buffer.
        if state.buffer_len < c1i + 1:
            continue

        c1_candle = state.bar(c1i)

        # Pine lines 129-132: check if C1 qualifies.
        c1b = f_is_strong_bull(c1_candle, pcfg.doji_wick_pct, pcfg.c1_max_wick_pct)
        c1r = f_is_strong_bear(c1_candle, pcfg.doji_wick_pct, pcfg.c1_max_wick_pct)

        if not c1b and not c1r:
            continue

        # Pine lines 134-139: check all intermediates are hammers.
        all_hammers = True
        for j in range(1, dc + 1):  # Pine: for j = 1 to dc (inclusive)
            if not f_is_hammer(
                state.bar(j),
                pcfg.hammer_lower_wick_min,
                pcfg.hammer_upper_wick_max,
            ):
                all_hammers = False
                break

        # Pine lines 141-145: check all intermediates are shooting stars.
        all_stars = True
        for j in range(1, dc + 1):  # Pine: for j = 1 to dc (inclusive)
            if not f_is_shooting_star(
                state.bar(j),
                pcfg.sstar_upper_wick_min,
                pcfg.sstar_lower_wick_max,
            ):
                all_stars = False
                break

        # ── Bullish path (Pine lines 147-165) ──
        if c1b and all_hammers:
            c1_low_val = state.bar(c1i).low
            d1h = state.bar(d1i).high
            safe = True

            # Pine line 152: protected C1 — first hammer must not sweep C1 low.
            if state.bar(d1i).low < c1_low_val:
                safe = False

            # Pine lines 155-160: containment check.
            if safe:
                d1l = state.bar(d1i).low
                for j in range(1, d1i):  # Pine: for j = 1 to (d1i - 1)
                    bar_j = state.bar(j)
                    if bar_j.high > d1h or bar_j.low < d1l:
                        safe = False
                        break

            # Pine line 161: breakout validation.
            if (
                safe
                and f_is_mom_bull(c0, pcfg.momentum_wick_pct)
                and c0.close > max(state.bar(c1i).high, d1h)
            ):
                bull_multi = True
                m_c1_idx = c1i
                m_doji1_idx = d1i
                break

        # ── Bearish path (Pine lines 167-185) ──
        if c1r and all_stars:
            c1_high_val = state.bar(c1i).high
            d1l = state.bar(d1i).low
            safe = True

            # Pine line 172: protected C1 — first star must not sweep C1 high.
            if state.bar(d1i).high > c1_high_val:
                safe = False

            # Pine lines 175-180: containment check.
            if safe:
                d1h = state.bar(d1i).high
                for j in range(1, d1i):  # Pine: for j = 1 to (d1i - 1)
                    bar_j = state.bar(j)
                    if bar_j.high > d1h or bar_j.low < d1l:
                        safe = False
                        break

            # Pine line 181: breakdown validation.
            if (
                safe
                and f_is_mom_bear(c0, pcfg.momentum_wick_pct)
                and c0.close < min(state.bar(c1i).low, d1l)
            ):
                bear_multi = True
                m_c1_idx = c1i
                m_doji1_idx = d1i
                break

    return bull_multi, bear_multi, m_c1_idx, m_doji1_idx


# ═══════════════════════════════════════════════════════════
# ━━━ COMBINED SIGNALS (Pine lines 188-199) ━━━
# ═══════════════════════════════════════════════════════════


def _combine_signals(
    state: IndicatorState,
    pcfg: PatternConfig,
    bull_std: bool,
    bear_std: bool,
    bull_multi: bool,
    bear_multi: bool,
    m_c1_idx: int,
    m_doji1_idx: int,
) -> tuple[bool, bool, PatternType]:
    """
    Combine standard and multi-doji signals, apply color filter.

    Pine lines 192-199:
        bull_raw = bull_std or bull_multi
        bear_raw = bear_std or bear_multi

        bull_hi_prob = bull_std ? (...all green...) : bull_multi ? (...) : false
        bear_hi_prob = bear_std ? (...all red...)  : bear_multi ? (...) : false

        bull_signal = require_same_color ? (bull_raw and bull_hi_prob) : bull_raw
        bear_signal = require_same_color ? (bear_raw and bear_hi_prob) : bear_raw

    Returns
    -------
    tuple[bool, bool, PatternType]
        (bull_signal, bear_signal, pattern_type)
    """
    # Pine line 192-193.
    bull_raw = bull_std or bull_multi
    bear_raw = bear_std or bear_multi

    c0 = state.bar(0)

    # Pine lines 195-196: high-probability color check.
    # Bullish.
    if bull_std:
        bull_hi_prob = (
            f_is_green(state.bar(2))
            and f_is_green(state.bar(1))
            and f_is_green(c0)
        )
    elif bull_multi:
        bull_hi_prob = (
            f_is_green(state.bar(m_c1_idx))
            and f_is_green(state.bar(m_doji1_idx))
            and f_is_green(c0)
        )
    else:
        bull_hi_prob = False

    # Bearish.
    if bear_std:
        bear_hi_prob = (
            f_is_red(state.bar(2))
            and f_is_red(state.bar(1))
            and f_is_red(c0)
        )
    elif bear_multi:
        bear_hi_prob = (
            f_is_red(state.bar(m_c1_idx))
            and f_is_red(state.bar(m_doji1_idx))
            and f_is_red(c0)
        )
    else:
        bear_hi_prob = False

    # Pine lines 198-199: apply color filter.
    if pcfg.require_same_color:
        bull_signal = bull_raw and bull_hi_prob
        bear_signal = bear_raw and bear_hi_prob
    else:
        bull_signal = bull_raw
        bear_signal = bear_raw

    # Determine pattern type for signal metadata.
    if bull_std or bear_std:
        ptype = PatternType.STANDARD
    else:
        ptype = PatternType.MULTI_DOJI

    return bull_signal, bear_signal, ptype


# ═══════════════════════════════════════════════════════════
# ━━━ PUBLIC API ━━━
# ═══════════════════════════════════════════════════════════


def process_candle(
    state: IndicatorState,
    candle: Candle,
    config: AppConfig,
) -> Optional[Signal]:
    """
    Process a single completed candle through the sandwich pattern engine.

    This is the main entry point called once per closed 5-minute candle.
    It mutates ``state`` (adds the candle to the buffer) and returns a
    Signal if a pattern is detected, or None otherwise.

    Parameters
    ----------
    state : IndicatorState
        Mutable indicator state (candle buffer).
    candle : Candle
        The newly closed candle.
    config : AppConfig
        Application configuration.

    Returns
    -------
    Signal or None
        A Signal if a bull or bear sandwich was detected, else None.
    """
    # 1. Add candle to state buffer.
    state.add_candle(candle)

    pcfg = config.pattern

    # Need at least 3 candles for standard detection.
    if state.buffer_len < 3:
        return None

    # 2. Standard 3-candle detection.
    bull_std, bear_std = _detect_standard(state, pcfg)

    # 3. Multi-doji detection (only if standard didn't fire).
    bull_multi, bear_multi, m_c1_idx, m_doji1_idx = _detect_multi_doji(
        state, pcfg, bull_std, bear_std
    )

    # 4. Combine signals.
    bull_signal, bear_signal, pattern_type = _combine_signals(
        state, pcfg,
        bull_std, bear_std,
        bull_multi, bear_multi,
        m_c1_idx, m_doji1_idx,
    )

    # 5. Build Signal if triggered.
    if not bull_signal and not bear_signal:
        return None

    direction = SignalDirection.BULL if bull_signal else SignalDirection.BEAR

    signal = Signal(
        direction=direction,
        pattern_type=pattern_type,
        timestamp=candle.timestamp,
        ticker=config.ticker,
    )

    logger.info(
        "Sandwich Pattern detected: %s [%s] | %s | %s",
        signal.direction.value,
        signal.pattern_type.value,
        signal.ticker,
        signal.timestamp,
    )

    return signal
