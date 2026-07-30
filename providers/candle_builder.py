"""
Tick-to-candle aggregator.

Receives individual ticks from the cTrader spot stream and builds
fully closed OHLC candles at configurable timeframe boundaries.

Key guarantees:
    - Only **completed** candles are emitted (never partial).
    - A candle is considered complete when the first tick of the
      **next** time period arrives.
    - Candle timestamps are ISO-8601 UTC strings matching the
      format the engine expects.
    - Uses mid price ``(bid + ask) / 2`` as the canonical price,
      consistent with cTrader charting conventions.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from models import Candle


logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Tick:
    """
    A single market tick from the spot stream.

    Attributes
    ----------
    bid : float
        Bid price (normalized to decimal).
    ask : float
        Ask price (normalized to decimal).
    timestamp : float
        Unix timestamp in seconds.
    """

    bid: float
    ask: float
    timestamp: float

    @property
    def mid(self) -> float:
        """Mid price: ``(bid + ask) / 2``."""
        return (self.bid + self.ask) / 2.0


class CandleBuilder:
    """
    Aggregates ticks into OHLC candles at fixed time boundaries.

    The builder tracks the current period and updates OHLC values
    with each incoming tick. When a tick arrives that belongs to a
    new time period, the previous candle is finalized and emitted.

    Parameters
    ----------
    interval_seconds : int
        Candle timeframe in seconds (e.g. 300 for 5-minute candles).

    Example
    -------
    ::

        builder = CandleBuilder(interval_seconds=300)
        for tick in tick_stream:
            candle = builder.on_tick(tick)
            if candle is not None:
                # A completed 5-minute candle is ready.
                process(candle)
    """

    def __init__(self, interval_seconds: int = 300) -> None:
        self._interval = interval_seconds

        # Current period tracking.
        self._period_start: Optional[float] = None
        self._open: float = 0.0
        self._high: float = 0.0
        self._low: float = 0.0
        self._close: float = 0.0
        self._tick_count: int = 0

        # Tick count of the last completed candle (for display purposes).
        self._last_tick_count: int = 0

    def on_tick(self, tick: Tick) -> Optional[Candle]:
        """
        Process a single tick.

        If this tick crosses into a new time period, the previous
        candle is finalized and returned. Otherwise returns None.

        Parameters
        ----------
        tick : Tick
            The incoming tick with bid, ask, and timestamp.

        Returns
        -------
        Candle or None
            A completed candle if a period boundary was crossed,
            otherwise None.
        """
        price = tick.mid
        period_start = self._get_period_start(tick.timestamp)

        # First tick ever — initialize.
        if self._period_start is None:
            self._start_new_period(period_start, price)
            return None

        # Same period — update OHLC.
        if period_start == self._period_start:
            self._update_ohlc(price)
            return None

        # New period — finalize the previous candle.
        completed = self._finalize_candle()

        # Start the new period with this tick.
        self._start_new_period(period_start, price)

        return completed

    def _get_period_start(self, timestamp: float) -> float:
        """
        Calculate the period start for a given timestamp.

        Uses floor division to snap to the nearest boundary.

        Parameters
        ----------
        timestamp : float
            Unix timestamp in seconds.

        Returns
        -------
        float
            The period start as a Unix timestamp.
        """
        return (timestamp // self._interval) * self._interval

    def _start_new_period(self, period_start: float, price: float) -> None:
        """Initialize a new candle period with the first price."""
        self._period_start = period_start
        self._open = price
        self._high = price
        self._low = price
        self._close = price
        self._tick_count = 1

    def _update_ohlc(self, price: float) -> None:
        """Update the current candle with a new price."""
        self._high = max(self._high, price)
        self._low = min(self._low, price)
        self._close = price
        self._tick_count += 1

    def _finalize_candle(self) -> Candle:
        """
        Build and return the completed candle.

        The timestamp is formatted as an ISO-8601 UTC string
        (``YYYY-MM-DD HH:MM:SS``), matching the format the
        engine expects from the original Twelve Data provider.

        Returns
        -------
        Candle
            The completed OHLC candle.
        """
        assert self._period_start is not None

        # Format timestamp to match Twelve Data's format.
        dt = datetime.fromtimestamp(self._period_start, tz=timezone.utc)
        ts_str = dt.strftime("%Y-%m-%d %H:%M:%S")

        candle = Candle(
            timestamp=ts_str,
            open=round(self._open, 5),
            high=round(self._high, 5),
            low=round(self._low, 5),
            close=round(self._close, 5),
        )

        logger.info(
            "Candle complete: %s | O=%.5f H=%.5f L=%.5f C=%.5f (%d ticks)",
            candle.timestamp,
            candle.open,
            candle.high,
            candle.low,
            candle.close,
            self._tick_count,
        )

        # Preserve tick count for display before _start_new_period resets it.
        self._last_tick_count = self._tick_count

        return candle
