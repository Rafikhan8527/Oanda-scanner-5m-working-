"""
cTrader market data provider — concrete implementation.

Orchestrates all cTrader components into a single coherent provider
that implements the ``MarketDataProvider`` interface:

    CTraderAuth     → token management
    CTraderStream   → WebSocket transport
    CandleBuilder   → tick-to-candle aggregation
    asyncio.Queue   → candle delivery to the consumer

The engine calls ``get_next_closed_candle()`` and receives a standard
``Candle`` object — identical to what Twelve Data used to provide.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any

from config import AppConfig
from debug import log_candle_closed
from models import Candle
from providers.base import MarketDataProvider
from providers.candle_builder import CandleBuilder, Tick
from providers.ctrader_auth import CTraderAuth
from providers.ctrader_stream import CTraderStream, ReconnectConfig
from telegram import send_alert


logger = logging.getLogger(__name__)

# cTrader trendbar period enum values.
# Only the ones we need are listed here.
_TRENDBAR_PERIODS = {
    60: 1,       # M1
    120: 2,      # M2
    300: 3,      # M5
    600: 4,      # M10
    900: 5,      # M15
    1800: 6,     # M30
    3600: 7,     # H1
    14400: 8,    # H4
    43200: 9,    # H12
    86400: 10,   # D1
}

# cTrader Open API transmits all price integers (spot bid/ask,
# trendbar low/deltas) scaled by a fixed factor of 10^5.
# Divide raw values by this constant to obtain decimal prices.
CTRADER_PRICE_SCALE = 100_000


class CTraderProvider(MarketDataProvider):
    """
    Concrete market data provider using the cTrader Open API.

    Connects to cTrader via WebSocket (JSON protocol), subscribes
    to spot prices, builds candles from ticks, and delivers them
    to the engine through an async queue.

    Parameters
    ----------
    config : AppConfig
        Application configuration containing cTrader credentials
        and trading parameters.
    """

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._ctrader_cfg = config.ctrader

        # Auth manager — tokens live in tokens.json.
        self._auth = CTraderAuth(
            client_id=self._ctrader_cfg.client_id,
            client_secret=self._ctrader_cfg.client_secret,
            token_file=self._ctrader_cfg.token_file,
        )

        # Stream client — created fresh on each connect.
        self._stream: CTraderStream | None = None

        # Candle builder — aggregates ticks into OHLC.
        self._candle_builder = CandleBuilder(
            interval_seconds=config.interval_seconds,
        )

        # Queue for delivering completed candles to the consumer.
        self._candle_queue: asyncio.Queue[Candle] = asyncio.Queue()

        # Resolved symbol metadata.
        self._symbol_id: int = 0
        self._symbol_digits: int = 5

        # Connection state.
        self._connected = False

    # ── MarketDataProvider interface ────────────────────────

    async def connect(self) -> None:
        """
        Establish connection to cTrader and start streaming.

        Full sequence:
            1. Validate/refresh OAuth token
            2. Connect WebSocket
            3. Authenticate (app + account)
            4. Resolve symbol name → ID
            5. Fetch symbol digits for price normalization
            6. Subscribe to spot prices
        """
        # Get a valid access token (auto-refreshes if expired).
        access_token = await self._auth.get_valid_token()

        # Create the stream client.
        self._stream = CTraderStream(
            host=self._ctrader_cfg.host,
            port=self._ctrader_cfg.port,
            client_id=self._ctrader_cfg.client_id,
            client_secret=self._ctrader_cfg.client_secret,
            account_id=self._ctrader_cfg.account_id,
            access_token=access_token,
            reconnect=ReconnectConfig(),
        )

        # Register the spot callback.
        self._stream.set_spot_callback(self._on_spot_event)

        # Connect + authenticate.
        await self._stream.connect()

        # Resolve symbol.
        self._symbol_id = await self._stream.resolve_symbol_id(
            self._ctrader_cfg.symbol
        )

        # Fetch symbol digits for price normalization.
        self._symbol_digits = await self._stream.fetch_symbol_digits(
            self._symbol_id
        )
        logger.info(
            "Symbol %s (ID=%d, digits=%d)",
            self._ctrader_cfg.symbol,
            self._symbol_id,
            self._symbol_digits,
        )

        # Subscribe to spot prices.
        await self._stream.subscribe_spots(self._symbol_id)

        self._connected = True
        logger.info("cTrader provider connected and streaming")

    async def disconnect(self) -> None:
        """Gracefully shut down the connection."""
        self._connected = False
        if self._stream:
            await self._stream.disconnect()
            self._stream = None
        logger.info("cTrader provider disconnected")

    async def get_next_closed_candle(self) -> Candle:
        """
        Wait for and return the next fully closed candle.

        Blocks until a candle is available in the queue. Handles
        automatic reconnection if the connection drops.

        Returns
        -------
        Candle
            A completed OHLC candle.
        """
        while True:
            # Race between getting a candle from the queue and the
            # disconnect event being set.
            queue_task = asyncio.create_task(self._candle_queue.get())
            disconnect_task = asyncio.create_task(
                self._stream.disconnected_event.wait()
            )

            done, pending = await asyncio.wait(
                {queue_task, disconnect_task},
                return_when=asyncio.FIRST_COMPLETED,
            )

            # Cancel the loser.
            for task in pending:
                task.cancel()

            if queue_task in done:
                # A candle arrived normally.
                return queue_task.result()

            # Disconnect event won the race — connection is lost.
            logger.warning("Connection lost detected — starting recovery")
            # Send Telegram alert (non-blocking).
            await asyncio.to_thread(send_alert, "🔴 Connection lost", self._config)

            await self._reconnect()

            # After successful reconnect, send restored alert.
            await asyncio.to_thread(send_alert, "🟢 Connection restored", self._config)
            # Loop continues with fresh stream and cleared disconnect event.

    async def get_warmup_candles(self, count: int) -> list[Candle]:
        """
        Fetch historical candles for engine warmup.

        Uses cTrader's GetTrendbars endpoint to retrieve historical
        OHLC data matching the configured timeframe.

        Parameters
        ----------
        count : int
            Number of recent completed candles to retrieve.

        Returns
        -------
        list[Candle]
            Candles in chronological order (oldest first).
        """
        if not self._stream:
            raise RuntimeError("Not connected — call connect() first")

        # Map interval_seconds to cTrader trendbar period enum.
        period = _TRENDBAR_PERIODS.get(self._config.interval_seconds)
        if period is None:
            raise RuntimeError(
                f"Unsupported interval {self._config.interval_seconds}s "
                f"for historical trendbars. Supported: {list(_TRENDBAR_PERIODS.keys())}"
            )

        # Calculate time range.
        now_ms = int(time.time() * 1000)
        # Fetch extra bars to account for market closures.
        duration_ms = count * self._config.interval_seconds * 1000 * 2
        from_ms = now_ms - duration_ms

        raw_bars = await self._stream.fetch_trendbars(
            symbol_id=self._symbol_id,
            period=period,
            from_ts=from_ms,
            to_ts=now_ms,
        )

        if not raw_bars:
            logger.warning("No historical trendbars returned")
            return []

        # Parse trendbars into Candle objects.
        # cTrader trendbars have: low, deltaOpen, deltaHigh, deltaClose, timestamp
        # All delta values are relative to low and in integer format.
        # Prices are scaled by the fixed cTrader factor (10^5).
        candles: list[Candle] = []

        for bar in raw_bars:
            # Trendbar prices: low is the base, deltas are added to low.
            low_raw = bar.get("low", 0)
            low_price = low_raw / CTRADER_PRICE_SCALE

            delta_open = bar.get("deltaOpen", 0)
            delta_high = bar.get("deltaHigh", 0)
            delta_close = bar.get("deltaClose", 0)

            open_price = low_price + (delta_open / CTRADER_PRICE_SCALE)
            high_price = low_price + (delta_high / CTRADER_PRICE_SCALE)
            close_price = low_price + (delta_close / CTRADER_PRICE_SCALE)

            # Timestamp is in milliseconds.
            bar_ts = bar.get("utcTimestampInMinutes", 0)
            if bar_ts:
                # utcTimestampInMinutes is minutes since epoch.
                dt = datetime.fromtimestamp(bar_ts * 60, tz=timezone.utc)
            else:
                ts_ms = bar.get("timestamp", 0)
                dt = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)

            ts_str = dt.strftime("%Y-%m-%d %H:%M:%S")

            candles.append(Candle(
                timestamp=ts_str,
                open=round(open_price, 5),
                high=round(high_price, 5),
                low=round(low_price, 5),
                close=round(close_price, 5),
            ))

        # Sort chronologically and take the most recent `count`.
        candles.sort(key=lambda c: c.timestamp)

        if len(candles) > count:
            candles = candles[-count:]

        logger.info(
            "Warmup: %d candles. Range: %s → %s",
            len(candles),
            candles[0].timestamp if candles else "N/A",
            candles[-1].timestamp if candles else "N/A",
        )

        return candles

    # ── Spot event handler ──────────────────────────────────

    async def _on_spot_event(self, message: dict[str, Any]) -> None:
        """
        Handle an incoming spot event from the stream.

        Normalizes the integer prices to decimal, creates a Tick,
        and passes it to the candle builder. If a candle completes,
        it is pushed to the delivery queue.

        Parameters
        ----------
        message : dict
            Raw spot event message from the WebSocket.
        """
        payload = message.get("payload", {})
        symbol_id = payload.get("symbolId", 0)

        if symbol_id != self._symbol_id:
            return  # Not our symbol.

        # Extract bid/ask (integer format from cTrader).
        bid_raw = payload.get("bid")
        ask_raw = payload.get("ask")

        # bid and ask are optional — a message may contain only one.
        # We need both for a valid tick.
        if bid_raw is None or ask_raw is None:
            # Use the last known value if only one is present.
            # For simplicity, skip ticks with incomplete data.
            return

        # Normalize to decimal using the fixed cTrader price scale.
        bid = bid_raw / CTRADER_PRICE_SCALE
        ask = ask_raw / CTRADER_PRICE_SCALE

        tick = Tick(
            bid=bid,
            ask=ask,
            timestamp=time.time(),
        )

        # Feed to the candle builder.
        candle = self._candle_builder.on_tick(tick)
        if candle is not None:
            await self._candle_queue.put(candle)
            log_candle_closed(
                candle,
                digits=self._symbol_digits,
                interval_seconds=self._candle_builder._interval,
                tick_count=self._candle_builder._last_tick_count,
            )

    # ── Reconnection ────────────────────────────────────────

    async def _reconnect(self) -> None:
        """
        Handle reconnection after a connection drop.

        Refreshes the token, reconnects, resolves the symbol,
        and resubscribes to spot prices.
        """
        attempt = 0
        while True:
            attempt += 1
            logger.warning("Reconnect attempt #%d...", attempt)

            try:
                # Clean up old connection.
                if self._stream:
                    try:
                        await self._stream.disconnect()
                    except Exception:
                        pass

                # Refresh token if needed.
                try:
                    access_token = await self._auth.get_valid_token()
                    logger.info("Token refreshed")
                except Exception as exc:
                    logger.error("Token refresh failed during reconnect: %s", exc)
                    delay = min(10 * (2 ** (attempt - 1)), 60)
                    logger.info("Retrying in %.1f seconds...", delay)
                    await asyncio.sleep(delay)
                    continue

                # Create fresh stream.
                self._stream = CTraderStream(
                    host=self._ctrader_cfg.host,
                    port=self._ctrader_cfg.port,
                    client_id=self._ctrader_cfg.client_id,
                    client_secret=self._ctrader_cfg.client_secret,
                    account_id=self._ctrader_cfg.account_id,
                    access_token=access_token,
                    reconnect=ReconnectConfig(),
                )
                self._stream.set_spot_callback(self._on_spot_event)

                # Reconnect with backoff (handled by stream).
                await self._stream.reconnect()
                logger.info("WebSocket reconnected")

                # Re-resolve and re-subscribe.
                self._symbol_id = await self._stream.resolve_symbol_id(
                    self._ctrader_cfg.symbol
                )
                logger.info("Symbol resolved: %s (ID=%d)", self._ctrader_cfg.symbol, self._symbol_id)
                self._symbol_digits = await self._stream.fetch_symbol_digits(
                    self._symbol_id
                )
                await self._stream.subscribe_spots(self._symbol_id)
                logger.info("Subscribed to spot prices")

                self._connected = True
                logger.info("✅ Live scanning resumed")
                return

            except Exception as exc:
                logger.warning("Reconnect attempt #%d failed: %s", attempt, exc)
                delay = min(2 ** (attempt - 1), 60)
                logger.info("Retrying in %.1f seconds...", delay)
                await asyncio.sleep(delay)