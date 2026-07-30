"""
Indicator state management.

Maintains the minimal mutable state required for incremental
candle processing: a bounded candle buffer.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Optional

from models import Candle


@dataclass
class IndicatorState:
    """
    Complete indicator state for incremental processing.

    The candle buffer is a bounded deque that automatically discards
    the oldest candle when a new one is appended beyond ``max_size``.
    """

    candle_buffer: deque[Candle] = field(default_factory=deque)
    last_processed_ts: Optional[str] = None

    @classmethod
    def create(cls, buffer_size: int) -> IndicatorState:
        """
        Factory method to create a properly initialized state.

        Parameters
        ----------
        buffer_size : int
            Maximum number of candles to keep in the buffer.

        Returns
        -------
        IndicatorState
        """
        return cls(
            candle_buffer=deque(maxlen=buffer_size),
        )

    def add_candle(self, candle: Candle) -> None:
        """Append a candle to the buffer."""
        self.candle_buffer.append(candle)
        self.last_processed_ts = candle.timestamp

    def bar(self, lookback: int) -> Candle:
        """
        Access a candle by Pine-style lookback index.

        ``bar(0)`` is the current (most recent) candle.
        ``bar(1)`` is one bar ago, etc.

        This mirrors Pine Script's ``high[i]`` / ``low[i]`` indexing.

        Parameters
        ----------
        lookback : int
            Number of bars back from the current bar (0 = current).

        Returns
        -------
        Candle

        Raises
        ------
        IndexError
            If the lookback exceeds the buffer length.
        """
        buf = self.candle_buffer
        idx = len(buf) - 1 - lookback
        if idx < 0:
            raise IndexError(
                f"Lookback {lookback} exceeds buffer length {len(buf)}"
            )
        return buf[idx]

    @property
    def buffer_len(self) -> int:
        """Number of candles currently in the buffer."""
        return len(self.candle_buffer)
