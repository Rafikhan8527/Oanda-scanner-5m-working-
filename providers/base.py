"""
Abstract market data provider interface.

Any data source (cTrader, Twelve Data, Binance, etc.) can implement
this interface. The engine and main loop depend only on this
abstraction — never on a concrete provider.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from models import Candle


class MarketDataProvider(ABC):
    """
    Abstract base class for market data providers.

    A provider is responsible for:
        1. Establishing and maintaining a connection to its data source.
        2. Delivering fully closed OHLC candles on demand.
        3. Providing historical candles for engine warmup.
        4. Handling reconnection and recovery transparently.

    The consumer (main loop) interacts exclusively through:
        - ``connect()``   → prepare the data feed
        - ``disconnect()`` → clean shutdown
        - ``get_next_closed_candle()`` → block until the next bar closes
        - ``get_warmup_candles()``     → fetch historical bars for startup
    """

    @abstractmethod
    async def connect(self) -> None:
        """
        Establish a connection to the data source.

        This includes authentication, subscription setup, and any
        other initialization required before candles can be received.

        Raises
        ------
        ConnectionError
            If the connection cannot be established after retries.
        """

    @abstractmethod
    async def disconnect(self) -> None:
        """
        Gracefully shut down the connection.

        Unsubscribes from data feeds, closes sockets, and releases
        resources. Safe to call multiple times.
        """

    @abstractmethod
    async def get_next_closed_candle(self) -> Candle:
        """
        Wait for and return the next fully closed candle.

        This method blocks (awaits) until a complete candle is
        available. It never returns partial or in-progress candles.

        Returns
        -------
        Candle
            A completed OHLC candle matching the configured timeframe.
        """

    @abstractmethod
    async def get_warmup_candles(self, count: int) -> list[Candle]:
        """
        Fetch historical candles for engine warmup.

        Parameters
        ----------
        count : int
            Number of recent completed candles to retrieve.

        Returns
        -------
        list[Candle]
            Candles in chronological order (oldest first).

        Raises
        ------
        RuntimeError
            If historical data cannot be retrieved.
        """
