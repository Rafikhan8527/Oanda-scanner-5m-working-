"""
Unit tests for the candle builder.

Verifies that ticks are correctly aggregated into OHLC candles
at 5-minute boundaries, and that only completed candles are emitted.
"""

import unittest
from providers.candle_builder import CandleBuilder, Tick


class TestCandleBuilder(unittest.TestCase):
    """Tests for CandleBuilder tick-to-candle aggregation."""

    def setUp(self) -> None:
        """Create a 5-minute candle builder for each test."""
        self.builder = CandleBuilder(interval_seconds=300)

    def test_first_tick_returns_none(self) -> None:
        """The very first tick should not produce a candle."""
        tick = Tick(bid=2650.00, ask=2650.10, timestamp=1000.0)
        result = self.builder.on_tick(tick)
        self.assertIsNone(result)

    def test_same_period_ticks_return_none(self) -> None:
        """Ticks within the same period should not produce a candle."""
        # Period boundary at 900 (300 * 3 = 900)
        base_ts = 900.0

        self.builder.on_tick(Tick(bid=2650.00, ask=2650.10, timestamp=base_ts))
        self.builder.on_tick(Tick(bid=2651.00, ask=2651.10, timestamp=base_ts + 60))
        self.builder.on_tick(Tick(bid=2649.00, ask=2649.10, timestamp=base_ts + 120))
        result = self.builder.on_tick(Tick(bid=2650.50, ask=2650.60, timestamp=base_ts + 240))

        self.assertIsNone(result)

    def test_boundary_crossing_emits_candle(self) -> None:
        """A tick in a new period should emit the previous candle."""
        # Period 1: 300-599
        self.builder.on_tick(Tick(bid=2650.00, ask=2650.10, timestamp=300.0))
        self.builder.on_tick(Tick(bid=2655.00, ask=2655.10, timestamp=360.0))  # High
        self.builder.on_tick(Tick(bid=2648.00, ask=2648.10, timestamp=420.0))  # Low
        self.builder.on_tick(Tick(bid=2652.00, ask=2652.10, timestamp=500.0))  # Close

        # Period 2: 600+ → should emit period 1 candle
        candle = self.builder.on_tick(Tick(bid=2653.00, ask=2653.10, timestamp=600.0))

        self.assertIsNotNone(candle)
        # Mid prices: open=(2650+2650.10)/2, high=(2655+2655.10)/2, etc.
        self.assertAlmostEqual(candle.open, 2650.05, places=2)
        self.assertAlmostEqual(candle.high, 2655.05, places=2)
        self.assertAlmostEqual(candle.low, 2648.05, places=2)
        self.assertAlmostEqual(candle.close, 2652.05, places=2)
        self.assertEqual(candle.timestamp, "1970-01-01 00:05:00")

    def test_single_tick_candle(self) -> None:
        """A candle with only one tick should have O=H=L=C."""
        self.builder.on_tick(Tick(bid=2650.00, ask=2650.10, timestamp=300.0))

        candle = self.builder.on_tick(Tick(bid=2653.00, ask=2653.10, timestamp=600.0))

        self.assertIsNotNone(candle)
        mid = (2650.00 + 2650.10) / 2
        self.assertAlmostEqual(candle.open, mid, places=2)
        self.assertAlmostEqual(candle.high, mid, places=2)
        self.assertAlmostEqual(candle.low, mid, places=2)
        self.assertAlmostEqual(candle.close, mid, places=2)

    def test_multiple_boundaries(self) -> None:
        """Crossing multiple boundaries should emit candles correctly."""
        # Period 0-299
        self.builder.on_tick(Tick(bid=100.0, ask=100.0, timestamp=0.0))

        # Period 300-599 → emit period 0
        c1 = self.builder.on_tick(Tick(bid=200.0, ask=200.0, timestamp=300.0))
        self.assertIsNotNone(c1)
        self.assertAlmostEqual(c1.open, 100.0, places=2)

        # Period 600-899 → emit period 300
        c2 = self.builder.on_tick(Tick(bid=300.0, ask=300.0, timestamp=600.0))
        self.assertIsNotNone(c2)
        self.assertAlmostEqual(c2.open, 200.0, places=2)

    def test_never_emits_partial(self) -> None:
        """No candle should be emitted without a boundary crossing."""
        # Feed 100 ticks in the same period.
        for i in range(100):
            result = self.builder.on_tick(
                Tick(bid=2650.0 + i * 0.01, ask=2650.1 + i * 0.01, timestamp=300.0 + i)
            )
            self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
