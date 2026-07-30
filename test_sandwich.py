"""
Comprehensive test suite for the Sandwich Pattern Scanner.

Tests cover:
    1. All candle classification functions against known candle data.
    2. Standard 3-candle detection (bullish and bearish).
    3. Multi-doji detection.
    4. Color filter logic.
    5. Edge cases (zero-range candles, insufficient buffer, etc.).
    6. Duplicate signal protection.

Run with:
    python test_sandwich.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

from models import Candle, SignalDirection, PatternType, Signal
from config import AppConfig, PatternConfig
from patterns import (
    f_range, f_body, f_upper_wick, f_lower_wick,
    f_is_green, f_is_red, f_is_doji,
    f_is_mom_bull, f_is_mom_bear,
    f_is_hammer, f_is_shooting_star,
    f_is_strong_bull, f_is_strong_bear,
)
from state import IndicatorState
from engine import process_candle


# ═══════════════════════════════════════════════════════════
# ━━━ TEST HELPERS ━━━
# ═══════════════════════════════════════════════════════════

_pass_count = 0
_fail_count = 0


def assert_eq(label: str, actual, expected) -> None:
    global _pass_count, _fail_count
    if actual == expected:
        _pass_count += 1
    else:
        _fail_count += 1
        print(f"  FAIL: {label}: expected {expected!r}, got {actual!r}")


def assert_close(label: str, actual: float, expected: float, tol: float = 1e-6) -> None:
    global _pass_count, _fail_count
    if abs(actual - expected) <= tol:
        _pass_count += 1
    else:
        _fail_count += 1
        print(f"  FAIL: {label}: expected ~{expected}, got {actual} (delta={abs(actual-expected)})")


def assert_true(label: str, value: bool) -> None:
    assert_eq(label, value, True)


def assert_false(label: str, value: bool) -> None:
    assert_eq(label, value, False)


def make_candle(
    o: float, h: float, l: float, c: float, ts: str = "2024-01-01 00:00:00"
) -> Candle:
    return Candle(timestamp=ts, open=o, high=h, low=l, close=c)


def make_config(**overrides) -> AppConfig:
    """Create default config, optionally overriding PatternConfig fields."""
    pcfg_defaults = {
        "doji_wick_pct": 60.0,
        "momentum_wick_pct": 20.0,
        "hammer_lower_wick_min": 42.0,
        "hammer_upper_wick_max": 28.5,
        "sstar_upper_wick_min": 42.0,
        "sstar_lower_wick_max": 28.5,
        "c1_max_wick_pct": 40.0,
        "enable_multi_doji": True,
        "max_dojis": 4,
        "require_same_color": False,
    }
    pcfg_defaults.update(overrides)
    return AppConfig(
        ticker="TEST",
        interval="5min",
        interval_seconds=300,
        pattern=PatternConfig(**pcfg_defaults),
    )


def make_state() -> IndicatorState:
    """Create a standard test state with buffer size 7."""
    return IndicatorState.create(buffer_size=7)


def feed_warmup(state: IndicatorState, config: AppConfig, count: int = 14) -> None:
    """Feed neutral warmup candles to fill the buffer."""
    for i in range(count):
        warmup = make_candle(100, 102, 98, 101, ts=f"2024-01-01 00:{i:02d}:00")
        process_candle(state, warmup, config)


# ═══════════════════════════════════════════════════════════
# ━━━ TEST: CANDLE METRICS ━━━
# ═══════════════════════════════════════════════════════════

def test_candle_metrics():
    print("Testing candle metrics...")

    # Green candle: O=100, H=105, L=99, C=104
    c = make_candle(100, 105, 99, 104)
    assert_close("range", f_range(c), 6.0)
    assert_close("body", f_body(c), 4.0)
    assert_close("upper_wick", f_upper_wick(c), 1.0)   # 105 - max(104, 100) = 1
    assert_close("lower_wick", f_lower_wick(c), 1.0)   # min(104, 100) - 99 = 1
    assert_true("is_green", f_is_green(c))
    assert_false("is_red", f_is_red(c))

    # Red candle: O=104, H=105, L=99, C=100
    c = make_candle(104, 105, 99, 100)
    assert_close("body_red", f_body(c), 4.0)
    assert_close("upper_wick_red", f_upper_wick(c), 1.0)  # 105 - 104 = 1
    assert_close("lower_wick_red", f_lower_wick(c), 1.0)  # 100 - 99 = 1
    assert_false("is_green_red", f_is_green(c))
    assert_true("is_red_red", f_is_red(c))

    # Zero range candle
    c = make_candle(100, 100, 100, 100)
    assert_close("range_zero", f_range(c), 0.0)


# ═══════════════════════════════════════════════════════════
# ━━━ TEST: DOJI DETECTION ━━━
# ═══════════════════════════════════════════════════════════

def test_doji():
    print("Testing doji detection...")

    # Doji: range=10, body=2, wick%=(10-2)/10*100=80% >= 60%
    c = make_candle(101, 105, 95, 103)  # body=2, range=10
    assert_true("doji_yes", f_is_doji(c, 60.0))

    # Not doji: range=10, body=6, wick%=(10-6)/10*100=40% < 60%
    c = make_candle(100, 106, 96, 106)  # body=6, range=10
    assert_false("doji_no", f_is_doji(c, 60.0))

    # Zero range: never a doji
    c = make_candle(100, 100, 100, 100)
    assert_false("doji_zero_range", f_is_doji(c, 60.0))


# ═══════════════════════════════════════════════════════════
# ━━━ TEST: MOMENTUM CANDLES ━━━
# ═══════════════════════════════════════════════════════════

def test_momentum():
    print("Testing momentum candle detection...")

    # Bullish momentum: green, upper wick < 20% of range.
    c = make_candle(100, 110, 100, 109.5)
    assert_true("mom_bull_yes", f_is_mom_bull(c, 20.0))

    # Not bullish momentum: upper wick too large.
    c = make_candle(100, 110, 100, 107)
    assert_false("mom_bull_no_wick", f_is_mom_bull(c, 20.0))

    # Not bullish momentum: red candle.
    c = make_candle(109.5, 110, 100, 100)
    assert_false("mom_bull_red", f_is_mom_bull(c, 20.0))

    # Bearish momentum: red, lower wick < 20% of range.
    c = make_candle(110, 110, 100, 100.5)
    assert_true("mom_bear_yes", f_is_mom_bear(c, 20.0))

    # Not bearish momentum: lower wick too large.
    c = make_candle(110, 110, 100, 103)
    assert_false("mom_bear_no_wick", f_is_mom_bear(c, 20.0))


# ═══════════════════════════════════════════════════════════
# ━━━ TEST: HAMMER & SHOOTING STAR ━━━
# ═══════════════════════════════════════════════════════════

def test_hammer():
    print("Testing hammer detection...")

    # Hammer: lower_wick >= 42%, upper_wick <= 28.5%
    c = make_candle(107, 108, 100, 106)
    assert_true("hammer_yes", f_is_hammer(c, 42.0, 28.5))

    # Not hammer: lower wick too small.
    c = make_candle(100, 110, 99, 108)
    assert_false("hammer_no_lower", f_is_hammer(c, 42.0, 28.5))


def test_shooting_star():
    print("Testing shooting star detection...")

    # Shooting star: upper_wick >= 42%, lower_wick <= 28.5%
    c = make_candle(103, 110, 100, 102)
    assert_true("sstar_yes", f_is_shooting_star(c, 42.0, 28.5))

    # Not shooting star: upper wick too small.
    c = make_candle(100, 103, 95, 102)
    assert_false("sstar_no_upper", f_is_shooting_star(c, 42.0, 28.5))


# ═══════════════════════════════════════════════════════════
# ━━━ TEST: STRONG BULL/BEAR ━━━
# ═══════════════════════════════════════════════════════════

def test_strong_candles():
    print("Testing strong bull/bear detection...")

    c = make_candle(100, 108, 99, 107)
    assert_true("strong_bull_yes", f_is_strong_bull(c, 60.0, 40.0))

    # Not strong bull: is a doji (body too small).
    c = make_candle(103, 110, 100, 104)
    assert_false("strong_bull_doji", f_is_strong_bull(c, 60.0, 40.0))

    # Strong bear: red, not doji, max wick <= 40%.
    c = make_candle(107, 108, 99, 100)
    assert_true("strong_bear_yes", f_is_strong_bear(c, 60.0, 40.0))


# ═══════════════════════════════════════════════════════════
# ━━━ TEST: STANDARD 3-CANDLE DETECTION ━━━
# ═══════════════════════════════════════════════════════════

def test_standard_bullish():
    print("Testing standard bullish detection...")

    config = make_config()
    state = make_state()
    feed_warmup(state, config)

    c1 = make_candle(100, 108, 99, 107, ts="2024-01-01 01:00:00")
    c2 = make_candle(107, 108, 100, 106, ts="2024-01-01 01:05:00")
    c3 = make_candle(108, 118, 108, 117, ts="2024-01-01 01:10:00")

    process_candle(state, c1, config)
    process_candle(state, c2, config)
    signal = process_candle(state, c3, config)

    assert_true("std_bull_signal_exists", signal is not None)
    if signal:
        assert_eq("std_bull_direction", signal.direction, SignalDirection.BULL)
        assert_eq("std_bull_pattern", signal.pattern_type, PatternType.STANDARD)
        assert_eq("std_bull_timestamp", signal.timestamp, "2024-01-01 01:10:00")


def test_standard_bearish():
    print("Testing standard bearish detection...")

    config = make_config()
    state = make_state()
    feed_warmup(state, config)

    c1 = make_candle(107, 108, 99, 100, ts="2024-01-01 01:00:00")
    c2 = make_candle(102, 108, 100, 101, ts="2024-01-01 01:05:00")
    c3 = make_candle(99, 99, 89, 89.5, ts="2024-01-01 01:10:00")

    process_candle(state, c1, config)
    process_candle(state, c2, config)
    signal = process_candle(state, c3, config)

    assert_true("std_bear_signal_exists", signal is not None)
    if signal:
        assert_eq("std_bear_direction", signal.direction, SignalDirection.BEAR)
        assert_eq("std_bear_pattern", signal.pattern_type, PatternType.STANDARD)
        assert_eq("std_bear_timestamp", signal.timestamp, "2024-01-01 01:10:00")


# ═══════════════════════════════════════════════════════════
# ━━━ TEST: STANDARD REJECTION CASES ━━━
# ═══════════════════════════════════════════════════════════

def test_standard_rejection_unprotected_c1():
    print("Testing standard rejection: unprotected C1...")

    config = make_config()
    state = make_state()
    feed_warmup(state, config)

    # C1 strong bull, but C2 (hammer) low < C1 low -- unprotected.
    c1 = make_candle(100, 108, 99, 107, ts="2024-01-01 01:00:00")
    c2 = make_candle(107, 108, 97, 106, ts="2024-01-01 01:05:00")  # low=97 < 99
    c3 = make_candle(108, 118, 108, 117, ts="2024-01-01 01:10:00")

    process_candle(state, c1, config)
    process_candle(state, c2, config)
    signal = process_candle(state, c3, config)

    assert_eq("reject_unprotected", signal, None)


def test_standard_rejection_no_breakout():
    print("Testing standard rejection: no breakout...")

    config = make_config()
    state = make_state()
    feed_warmup(state, config)

    c1 = make_candle(100, 108, 99, 107, ts="2024-01-01 01:00:00")
    c2 = make_candle(107, 108, 100, 106, ts="2024-01-01 01:05:00")
    # C3 close=107 not > max(108, 108) = 108. Not a breakout.
    c3 = make_candle(106, 107.5, 106, 107, ts="2024-01-01 01:10:00")

    process_candle(state, c1, config)
    process_candle(state, c2, config)
    signal = process_candle(state, c3, config)

    assert_eq("reject_no_breakout", signal, None)


# ═══════════════════════════════════════════════════════════
# ━━━ TEST: MULTI-DOJI DETECTION ━━━
# ═══════════════════════════════════════════════════════════

def test_multi_doji_bullish():
    print("Testing multi-doji bullish detection (dc=2)...")

    config = make_config()
    state = make_state()
    feed_warmup(state, config)

    c1 = make_candle(100, 108, 99, 107, ts="2024-01-01 01:00:00")
    d1 = make_candle(107, 108, 100, 106, ts="2024-01-01 01:05:00")
    d2 = make_candle(106, 107, 101, 105, ts="2024-01-01 01:10:00")

    assert_true("d2_is_hammer", f_is_hammer(d2, 42.0, 28.5))

    c3 = make_candle(108, 118, 108, 117, ts="2024-01-01 01:15:00")

    process_candle(state, c1, config)
    process_candle(state, d1, config)
    process_candle(state, d2, config)
    signal = process_candle(state, c3, config)

    assert_true("multi_bull_signal_exists", signal is not None)
    if signal:
        assert_eq("multi_bull_direction", signal.direction, SignalDirection.BULL)
        assert_eq("multi_bull_pattern", signal.pattern_type, PatternType.MULTI_DOJI)


# ═══════════════════════════════════════════════════════════
# ━━━ TEST: COLOR FILTER ━━━
# ═══════════════════════════════════════════════════════════

def test_color_filter():
    print("Testing color filter (require_same_color)...")

    # With require_same_color=True, red C2 should be rejected.
    config_filter = make_config(require_same_color=True)
    state = make_state()
    feed_warmup(state, config_filter)

    c1 = make_candle(100, 108, 99, 107, ts="2024-01-01 01:00:00")
    c2 = make_candle(107, 108, 100, 106, ts="2024-01-01 01:05:00")  # red hammer
    c3 = make_candle(108, 118, 108, 117, ts="2024-01-01 01:10:00")

    process_candle(state, c1, config_filter)
    process_candle(state, c2, config_filter)
    signal = process_candle(state, c3, config_filter)

    assert_eq("color_filter_rejects", signal, None)

    # Same pattern with require_same_color=False should pass.
    config_no_filter = make_config(require_same_color=False)
    state2 = make_state()
    feed_warmup(state2, config_no_filter)

    process_candle(state2, c1, config_no_filter)
    process_candle(state2, c2, config_no_filter)
    signal2 = process_candle(state2, c3, config_no_filter)

    assert_true("no_color_filter_passes", signal2 is not None)


# ═══════════════════════════════════════════════════════════
# ━━━ TEST: EDGE CASES ━━━
# ═══════════════════════════════════════════════════════════

def test_insufficient_buffer():
    print("Testing insufficient buffer returns None...")

    config = make_config()
    state = make_state()

    c1 = make_candle(100, 105, 98, 103, ts="2024-01-01 00:00:00")
    c2 = make_candle(103, 106, 101, 105, ts="2024-01-01 00:05:00")

    signal1 = process_candle(state, c1, config)
    signal2 = process_candle(state, c2, config)

    assert_eq("insufficient_1", signal1, None)
    assert_eq("insufficient_2", signal2, None)


def test_zero_range_candle():
    print("Testing zero-range candle classification...")

    c = make_candle(100, 100, 100, 100)
    assert_false("zero_doji", f_is_doji(c, 60.0))
    assert_false("zero_mom_bull", f_is_mom_bull(c, 20.0))
    assert_false("zero_mom_bear", f_is_mom_bear(c, 20.0))
    assert_false("zero_hammer", f_is_hammer(c, 42.0, 28.5))
    assert_false("zero_sstar", f_is_shooting_star(c, 42.0, 28.5))
    assert_false("zero_strong_bull", f_is_strong_bull(c, 60.0, 40.0))
    assert_false("zero_strong_bear", f_is_strong_bear(c, 60.0, 40.0))


def test_no_signal_random_candles():
    print("Testing no signal on random non-pattern candles...")

    config = make_config()
    state = make_state()

    for i in range(20):
        c = make_candle(100, 102, 98, 101, ts=f"2024-01-01 00:{i:02d}:00")
        signal = process_candle(state, c, config)
        assert_eq(f"no_signal_bar_{i}", signal, None)


def test_multi_doji_disabled():
    print("Testing multi-doji disabled...")

    config = make_config(enable_multi_doji=False)
    state = make_state()
    feed_warmup(state, config)

    c1 = make_candle(100, 108, 99, 107, ts="2024-01-01 01:00:00")
    d1 = make_candle(107, 108, 100, 106, ts="2024-01-01 01:05:00")
    d2 = make_candle(106, 107, 101, 105, ts="2024-01-01 01:10:00")
    c3 = make_candle(108, 118, 108, 117, ts="2024-01-01 01:15:00")

    process_candle(state, c1, config)
    process_candle(state, d1, config)
    process_candle(state, d2, config)
    signal = process_candle(state, c3, config)

    assert_eq("multi_disabled", signal, None)


# ═══════════════════════════════════════════════════════════
# ━━━ TEST: DUPLICATE SIGNAL PROTECTION ━━━
# ═══════════════════════════════════════════════════════════

def test_duplicate_signal_protection():
    print("Testing duplicate signal protection...")

    from main import _is_duplicate_signal, _save_last_signal, _load_last_signal

    # Use a temp file for the test.
    fd, tmppath = tempfile.mkstemp(suffix=".json")
    os.close(fd)

    try:
        # Clean start: no duplicate.
        os.remove(tmppath)
        signal = Signal(
            direction=SignalDirection.BULL,
            pattern_type=PatternType.STANDARD,
            timestamp="2024-01-01 01:10:00",
            ticker="TEST",
        )

        assert_false("dup_no_file", _is_duplicate_signal(tmppath, signal))

        # Save signal, then check: should be duplicate.
        _save_last_signal(tmppath, signal)
        assert_true("dup_after_save", _is_duplicate_signal(tmppath, signal))

        # Different timestamp: not duplicate.
        signal2 = Signal(
            direction=SignalDirection.BULL,
            pattern_type=PatternType.STANDARD,
            timestamp="2024-01-01 01:15:00",
            ticker="TEST",
        )
        assert_false("dup_diff_ts", _is_duplicate_signal(tmppath, signal2))

        # Verify persisted data structure.
        data = _load_last_signal(tmppath)
        assert_eq("dup_data_ts", data["timestamp"], "2024-01-01 01:10:00")
        assert_eq("dup_data_dir", data["direction"], "BULL")

    finally:
        if os.path.exists(tmppath):
            os.remove(tmppath)


# ═══════════════════════════════════════════════════════════
# ━━━ TEST: TELEGRAM MESSAGE FORMAT ━━━
# ═══════════════════════════════════════════════════════════

def test_telegram_message_format():
    print("Testing Telegram message format...")

    from telegram import _format_signal_message

    signal = Signal(
        direction=SignalDirection.BULL,
        pattern_type=PatternType.STANDARD,
        timestamp="2024-01-01 01:10:00",
        ticker="GOLD",
    )

    msg = _format_signal_message(signal, "5min")
    assert_true("msg_has_ticker", "GOLD" in msg)
    assert_true("msg_has_timeframe", "5M" in msg)
    assert_true("msg_has_bullish", "Bullish" in msg)
    assert_true("msg_has_pattern", "Sandwich Pattern Detected" in msg)
    # Must NOT contain trade terminology.
    assert_false("msg_no_entry", "Entry" in msg)
    assert_false("msg_no_stop", "Stop" in msg)
    assert_false("msg_no_atr", "ATR" in msg)

    # Bearish signal.
    signal_bear = Signal(
        direction=SignalDirection.BEAR,
        pattern_type=PatternType.STANDARD,
        timestamp="2024-01-01 01:10:00",
        ticker="GOLD",
    )
    msg_bear = _format_signal_message(signal_bear, "5min")
    assert_true("msg_bear_has_bearish", "Bearish" in msg_bear)


# ═══════════════════════════════════════════════════════════
# ━━━ RUNNER ━━━
# ═══════════════════════════════════════════════════════════

def main():
    print("=" * 60)
    print("Sandwich Pattern Scanner -- Test Suite")
    print("=" * 60)

    test_candle_metrics()
    test_doji()
    test_momentum()
    test_hammer()
    test_shooting_star()
    test_strong_candles()
    test_standard_bullish()
    test_standard_bearish()
    test_standard_rejection_unprotected_c1()
    test_standard_rejection_no_breakout()
    test_multi_doji_bullish()
    test_color_filter()
    test_insufficient_buffer()
    test_zero_range_candle()
    test_no_signal_random_candles()
    test_multi_doji_disabled()
    test_duplicate_signal_protection()
    test_telegram_message_format()

    print()
    print("=" * 60)
    total = _pass_count + _fail_count
    print(f"Results: {_pass_count}/{total} passed, {_fail_count} failed")
    print("=" * 60)

    if _fail_count > 0:
        sys.exit(1)
    else:
        print("ALL TESTS PASSED [OK]")


if __name__ == "__main__":
    main()
