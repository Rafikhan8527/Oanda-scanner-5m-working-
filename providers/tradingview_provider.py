"""
TradingView market data provider — concrete implementation.

Uses the ``tvkit`` library to stream real-time OHLCV data from TradingView
and implements the ``MarketDataProvider`` interface as a drop-in replacement
for ``CTraderProvider``.

Key differences from cTrader:
    - tvkit delivers complete OHLCV bars (no tick-to-candle aggregation needed)
    - CandleBuilder is NOT used — TradingView aggregates candles server-side
    - Reconnection is handled by tvkit's built-in exponential backoff
    - Authentication is anonymous (free tier, 5000-bar limit)

Architecture:
    TradingView WebSocket → OHLCV bars → bar boundary detection → Candle → queue

IMPORTANT — Client isolation:
    This provider uses **separate** OHLCV client instances for streaming and
    historical data.  tvkit's ``_prepare_chart_session()`` tears down the
    underlying WebSocket when called a second time on the same client, so a
    ``get_historical_ohlcv()`` call on the streaming client would silently
    kill the live ``get_ohlcv()`` generator.  Two independent clients avoid
    this race entirely.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timezone

from pydantic import ValidationError

from config import AppConfig
from debug import log_candle_closed
from models import Candle
from providers.base import MarketDataProvider
from tvkit.api.chart.ohlcv import OHLCV, OHLCVBar, OHLCVResponse
from tvkit.api.chart.models.ohlcv import TimescaleUpdateResponse

logger = logging.getLogger(__name__)

# ── Interval mapping: seconds → tvkit interval string ──
# tvkit uses string identifiers for chart intervals.
_INTERVAL_MAP: dict[int, str] = {
    60: "1",       # 1 minute
    180: "3",      # 3 minutes
    300: "5",      # 5 minutes
    600: "10",     # 10 minutes
    900: "15",     # 15 minutes
    1800: "30",    # 30 minutes
    3600: "60",    # 1 hour
    7200: "120",   # 2 hours
    14400: "240",  # 4 hours
    86400: "1D",   # 1 day
}

# Maximum bars per historical fetch (anonymous/free tier).
_MAX_HISTORICAL_BARS = 5000


class TradingViewProvider(MarketDataProvider):
    """
    Concrete market data provider using TradingView via tvkit.

    Connects to TradingView's WebSocket, streams real-time OHLCV bars,
    detects bar closures by timestamp boundary changes, and delivers
    completed candles through an async queue.

    Uses separate OHLCV client instances for streaming and historical
    fetches to prevent connection corruption.

    Parameters
    ----------
    config : AppConfig
        Application configuration containing symbol, interval,
        and other trading parameters.
    """

    def __init__(self, config: AppConfig) -> None:
        self._config = config

        # ── Symbol resolution ──
        # Priority: TV_SYMBOL env var → OANDA:{CTRADER_SYMBOL} fallback.
        tv_symbol_env = os.getenv("TV_SYMBOL", "")
        if tv_symbol_env:
            self._symbol = tv_symbol_env
        else:
            self._symbol = f"OANDA:{config.ctrader.symbol}"

        # ── Interval mapping ──
        tv_interval = _INTERVAL_MAP.get(config.interval_seconds)
        if tv_interval is None:
            raise ValueError(
                f"Unsupported interval {config.interval_seconds}s for TradingView. "
                f"Supported: {list(_INTERVAL_MAP.keys())}"
            )
        self._interval = tv_interval

        # ── Digits for debug display ──
        # Default 2 for XAUUSD; override via TV_DIGITS env var.
        self._digits = int(os.getenv("TV_DIGITS", "2"))

        # ── Queue for delivering completed candles to the consumer ──
        self._candle_queue: asyncio.Queue[Candle] = asyncio.Queue()

        # ── tvkit clients ──
        # IMPORTANT: Separate clients to avoid connection corruption.
        # The stream client stays connected for get_ohlcv_raw().
        # The history client is created fresh for each get_historical_ohlcv() call.
        self._stream_client: OHLCV | None = None
        self._stream_task: asyncio.Task | None = None
        self._connected = False

    # ── MarketDataProvider interface ────────────────────────

    async def connect(self) -> None:
        """
        Establish connection to TradingView and start streaming.

        Creates the streaming OHLCV client, enters the async context
        manager, and starts the background streaming task.
        """
        logger.info(
            "Connecting to TradingView — symbol=%s, interval=%s",
            self._symbol,
            self._interval,
        )

        # Create the streaming client.
        self._stream_client = OHLCV(
            max_attempts=5,
            base_backoff=1.0,
            max_backoff=30.0,
        )
        await self._stream_client.__aenter__()

        # Start the background streaming task.
        self._stream_task = asyncio.create_task(
            self._stream_loop(),
            name="tv-stream-loop",
        )

        self._connected = True
        logger.info("TradingView provider connected and streaming")

    async def disconnect(self) -> None:
        """Gracefully shut down the connection."""
        self._connected = False

        # Cancel the streaming task.
        if self._stream_task and not self._stream_task.done():
            self._stream_task.cancel()
            try:
                await self._stream_task
            except asyncio.CancelledError:
                pass
            self._stream_task = None

        # Exit the streaming client context manager.
        if self._stream_client:
            try:
                await self._stream_client.__aexit__(None, None, None)
            except Exception as exc:
                logger.warning("Error closing streaming client: %s", exc)
            self._stream_client = None

        logger.info("TradingView provider disconnected")

    async def get_next_closed_candle(self) -> Candle:
        """
        Wait for and return the next fully closed candle.

        Blocks until a candle is available in the queue. The background
        streaming task pushes completed candles here.

        Returns
        -------
        Candle
            A completed OHLC candle.
        """
        while True:
            try:
                # Wait for a candle with a generous timeout.
                # 3× the interval gives plenty of margin for delayed bars.
                timeout = self._config.interval_seconds * 3
                candle = await asyncio.wait_for(
                    self._candle_queue.get(),
                    timeout=timeout,
                )
                return candle

            except asyncio.TimeoutError:
                logger.warning(
                    "No candle received in %ds — stream may be stalled. "
                    "Continuing to wait...",
                    self._config.interval_seconds * 3,
                )
                # Check if the stream task is still alive.
                if self._stream_task and self._stream_task.done():
                    exc = self._stream_task.exception()
                    logger.error(
                        "Stream task died: %s — restarting stream", exc
                    )
                    await self._restart_stream()
                # Loop continues waiting.

    async def get_warmup_candles(self, count: int) -> list[Candle]:
        """
        Fetch historical candles for engine warmup.

        Uses a **separate** OHLCV client instance so the streaming
        connection is not disrupted.

        Parameters
        ----------
        count : int
            Number of recent completed candles to retrieve.

        Returns
        -------
        list[Candle]
            Candles in chronological order (oldest first).
        """
        # Cap to tvkit's anonymous limit.
        fetch_count = min(count, _MAX_HISTORICAL_BARS)

        logger.info(
            "Fetching %d historical candles for %s (interval=%s)...",
            fetch_count,
            self._symbol,
            self._interval,
        )

        # ── Create a SEPARATE client for historical fetches ──
        # This is critical: using the streaming client would kill
        # the live WebSocket connection.
        history_client = OHLCV(
            max_attempts=5,
            base_backoff=1.0,
            max_backoff=30.0,
        )

        try:
            async with history_client:
                bars = await history_client.get_historical_ohlcv(
                    exchange_symbol=self._symbol,
                    interval=self._interval,
                    bars_count=fetch_count,
                )
        except Exception as exc:
            logger.error("Historical fetch failed: %s", exc)
            raise

        if not bars:
            logger.warning("No historical bars returned from TradingView")
            return []

        # Convert OHLCVBar objects to our Candle model.
        # tvkit returns bars sorted ascending (oldest first).
        candles: list[Candle] = []
        for bar in bars:
            candle = self._bar_to_candle(bar)
            candles.append(candle)

        # Log the age of the most recent bar for debugging.
        if candles:
            last_ts = candles[-1].timestamp
            last_dt = datetime.strptime(last_ts, "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone.utc
            )
            age_minutes = (datetime.now(timezone.utc) - last_dt).total_seconds() / 60
            logger.info(
                "Historical data: newest bar is %s (%.1f minutes ago)",
                last_ts,
                age_minutes,
            )
            if age_minutes > 60:
                logger.warning(
                    "⚠️  Newest historical bar is %.0f minutes old. "
                    "If this is a forex symbol (OANDA:*), the market may be "
                    "closed (weekends). For 24/7 crypto, use BITSTAMP:BTCUSD "
                    "or BINANCE:BTCUSDT.",
                    age_minutes,
                )

        # Drop the last bar — it may be the currently forming (incomplete) bar.
        # We only want fully closed candles for warmup.
        if len(candles) > 1:
            candles = candles[:-1]

        # Trim to requested count.
        if len(candles) > count:
            candles = candles[-count:]

        logger.info(
            "Warmup: %d candles. Range: %s → %s",
            len(candles),
            candles[0].timestamp if candles else "N/A",
            candles[-1].timestamp if candles else "N/A",
        )

        return candles

    # ── Streaming loop (background task) ────────────────────

    async def _stream_loop(self) -> None:
        """
        Background task that streams real-time OHLCV bars.

        Uses tvkit's ``get_ohlcv_raw()`` to receive raw WebSocket messages
        and implements robust candle closure detection:

        1. **timescale_update** messages seed the tracker with the current
           forming bar.  If a timescale_update brings a bar with a NEWER
           timestamp than the tracked bar, the tracked bar is considered
           closed and pushed to the queue.

        2. **du** (data update) messages carry live bar updates.  When a
           du bar has a NEWER timestamp than the tracked bar, the tracked
           bar is closed.

        3. **Staleness filter**: du bars from candle periods that have
           already closed (bar_start + interval + 30s < now) are logged
           and skipped.  This eliminates TradingView's replay of recently
           completed bars during chart initialization.

        Automatically restarts on errors with exponential backoff.
        """
        attempt = 0
        interval_s = self._config.interval_seconds

        while self._connected:
            try:
                attempt += 1
                logger.info(
                    "Starting TradingView stream (attempt #%d) for %s...",
                    attempt,
                    self._symbol,
                )

                last_bar: OHLCVBar | None = None
                last_bar_timestamp: float | None = None
                last_du_time = time.monotonic()
                bars_received = 0
                stale_skipped = 0

                async for raw_data in self._stream_client.get_ohlcv_raw(
                    exchange_symbol=self._symbol,
                    interval=self._interval,
                    bars_count=1,
                ):
                    if not self._connected:
                        return

                    # Skip non-dict messages.
                    if not isinstance(raw_data, dict):
                        continue

                    message_type = raw_data.get("m")

                    # ── Handle timescale_update (initial/periodic seed) ──
                    # Uses TimescaleUpdateResponse (the dedicated parser)
                    # instead of OHLCVResponse — the latter uses the
                    # SeriesUpdate model which silently fails on
                    # timescale_update's different data structure,
                    # resulting in "0 bars" parsed.
                    if message_type == "timescale_update":
                        try:
                            ts_response = (
                                TimescaleUpdateResponse.model_validate(
                                    raw_data
                                )
                            )
                            ts_bars = ts_response.ohlcv_bars
                        except Exception as exc:
                            logger.debug(
                                "Failed to parse timescale_update: %s",
                                exc,
                            )
                            continue

                        logger.info(
                            "📦 timescale_update: %d bar(s)",
                            len(ts_bars),
                        )

                        if ts_bars:
                            seed_bar = ts_bars[-1]
                            seed_ts = seed_bar.timestamp
                            seed_dt = datetime.fromtimestamp(
                                seed_ts, tz=timezone.utc
                            )
                            seed_age = (
                                datetime.now(timezone.utc) - seed_dt
                            ).total_seconds()

                            logger.info(
                                "   seed: %s  O=%.2f C=%.2f  "
                                "(age=%.0fs)",
                                seed_dt.strftime("%H:%M:%S UTC"),
                                seed_bar.open,
                                seed_bar.close,
                                seed_age,
                            )

                            # Closure detection: if the seed has a NEWER
                            # timestamp, the previously tracked bar is
                            # fully closed.
                            if (
                                last_bar is not None
                                and last_bar_timestamp is not None
                                and seed_ts > last_bar_timestamp
                            ):
                                candle = self._bar_to_candle(last_bar)
                                await self._candle_queue.put(candle)

                                closed_dt = datetime.fromtimestamp(
                                    last_bar_timestamp,
                                    tz=timezone.utc,
                                )
                                logger.info(
                                    "✅ Bar closed (via timescale_update)"
                                    ": %s → new: %s",
                                    closed_dt.strftime("%H:%M:%S UTC"),
                                    seed_dt.strftime("%H:%M:%S UTC"),
                                )

                                log_candle_closed(
                                    candle,
                                    digits=self._digits,
                                    interval_seconds=interval_s,
                                    tick_count=0,
                                )
                                attempt = 0

                            # Update tracker (only if seed is at least
                            # as recent as what we're tracking).
                            if (
                                last_bar_timestamp is None
                                or seed_ts >= last_bar_timestamp
                            ):
                                last_bar = seed_bar
                                last_bar_timestamp = seed_ts
                                logger.info(
                                    "🔄 Tracking bar at %s",
                                    seed_dt.strftime("%H:%M:%S UTC"),
                                )

                        continue

                    # ── Handle du (real-time data update) ──
                    if message_type == "du":
                        try:
                            du_response = OHLCVResponse.model_validate(
                                raw_data
                            )
                            du_bars = du_response.ohlcv_bars
                        except Exception as exc:
                            logger.debug(
                                "Failed to parse du message: %s", exc
                            )
                            continue

                        # Extract bar_close_time for diagnostics.
                        bar_close_time: float | None = None
                        try:
                            for su in du_response.series_updates.values():
                                bar_close_time = (
                                    su.last_bar_status.bar_close_time
                                )
                                break
                        except Exception:
                            pass

                        now_mono = time.monotonic()
                        since_last = now_mono - last_du_time
                        last_du_time = now_mono
                        now_utc = datetime.now(timezone.utc)
                        now_utc_ts = now_utc.timestamp()

                        for bar in du_bars:
                            bars_received += 1
                            current_timestamp = bar.timestamp
                            bar_dt = datetime.fromtimestamp(
                                current_timestamp, tz=timezone.utc
                            )
                            bar_age = (
                                now_utc - bar_dt
                            ).total_seconds()

                            # ── Staleness filter ──
                            # A bar is stale if its close time has
                            # already passed (with 30s tolerance for
                            # network delay and final-tick updates).
                            bar_close_expected = (
                                current_timestamp + interval_s
                            )
                            if bar_close_expected + 30 < now_utc_ts:
                                stale_skipped += 1
                                if stale_skipped <= 5:
                                    logger.info(
                                        "⏭️  Stale du #%d: %s "
                                        "(age=%.0fs, closed "
                                        "%.0fs ago) — skipping",
                                        bars_received,
                                        bar_dt.strftime(
                                            "%H:%M:%S UTC"
                                        ),
                                        bar_age,
                                        now_utc_ts
                                        - bar_close_expected,
                                    )
                                elif stale_skipped == 6:
                                    logger.info(
                                        "⏭️  (suppressing further "
                                        "stale bar messages)"
                                    )
                                continue

                            # ── Skip backward du bars ──
                            # If we're tracking a newer bar (e.g.
                            # seeded by timescale_update), ignore du
                            # bars from older periods.
                            if (
                                last_bar_timestamp is not None
                                and current_timestamp
                                < last_bar_timestamp
                            ):
                                stale_skipped += 1
                                if stale_skipped <= 5:
                                    tracked_dt = (
                                        datetime.fromtimestamp(
                                            last_bar_timestamp,
                                            tz=timezone.utc,
                                        )
                                    )
                                    logger.info(
                                        "⏭️  Out-of-order du #%d: "
                                        "%s (tracking %s) — "
                                        "skipping",
                                        bars_received,
                                        bar_dt.strftime(
                                            "%H:%M:%S UTC"
                                        ),
                                        tracked_dt.strftime(
                                            "%H:%M:%S UTC"
                                        ),
                                    )
                                continue

                            # Log for debugging.
                            if (
                                bars_received <= 10
                                or bars_received % 50 == 0
                            ):
                                close_info = ""
                                if bar_close_time is not None:
                                    close_dt = datetime.fromtimestamp(
                                        bar_close_time,
                                        tz=timezone.utc,
                                    )
                                    close_info = (
                                        "  closes="
                                        + close_dt.strftime(
                                            "%H:%M:%S UTC"
                                        )
                                    )
                                logger.info(
                                    "📊 du bar #%d: %s  O=%.2f "
                                    "C=%.2f  (age=%.0fs, "
                                    "gap=%.1fs%s)",
                                    bars_received,
                                    bar_dt.strftime("%H:%M:%S UTC"),
                                    bar.open,
                                    bar.close,
                                    bar_age,
                                    since_last,
                                    close_info,
                                )

                            # ── Bar boundary detection ──
                            # Forward timestamp change means the
                            # previously tracked bar is fully closed.
                            # Uses > (not !=) to prevent false closures
                            # from out-of-order du messages.
                            if (
                                last_bar is not None
                                and last_bar_timestamp is not None
                                and current_timestamp
                                > last_bar_timestamp
                            ):
                                candle = self._bar_to_candle(last_bar)
                                await self._candle_queue.put(candle)

                                closed_dt = datetime.fromtimestamp(
                                    last_bar_timestamp,
                                    tz=timezone.utc,
                                )
                                logger.info(
                                    "✅ Bar closed (via du): "
                                    "%s → new: %s  "
                                    "(du bars: %d, "
                                    "stale skipped: %d)",
                                    closed_dt.strftime(
                                        "%H:%M:%S UTC"
                                    ),
                                    bar_dt.strftime(
                                        "%H:%M:%S UTC"
                                    ),
                                    bars_received,
                                    stale_skipped,
                                )

                                log_candle_closed(
                                    candle,
                                    digits=self._digits,
                                    interval_seconds=interval_s,
                                    tick_count=0,
                                )

                                # Reset attempt counter on successful
                                # delivery.
                                attempt = 0

                            # Track the current bar.
                            last_bar = bar
                            last_bar_timestamp = current_timestamp

                        continue

                    # ── Handle quote data (informational) ──
                    if message_type == "qsd":
                        logger.debug(
                            "Quote data update received "
                            "(connection alive)"
                        )
                        continue

                    # ── Skip other message types ──
                    if message_type in (
                        "quote_completed",
                        "series_loading",
                        "study_loading",
                        "series_completed",
                        "study_completed",
                    ):
                        logger.debug(
                            "Stream message: %s", message_type
                        )
                        continue

                    if message_type == "series_error":
                        logger.error(
                            "❌ Series error from TradingView: %s",
                            raw_data,
                        )
                        logger.error(
                            "Check symbol format and interval. "
                            "Symbol=%s, Interval=%s",
                            self._symbol,
                            self._interval,
                        )
                        break

                    # Unknown message type — log for debugging.
                    logger.debug(
                        "Skipping unknown message type '%s'",
                        message_type,
                    )

                # Generator exited normally — log and restart.
                logger.warning(
                    "⚠️  TradingView raw stream ended "
                    "(bars=%d, stale_skipped=%d) — restarting...",
                    bars_received,
                    stale_skipped,
                )

            except asyncio.CancelledError:
                logger.info("Stream loop cancelled — shutting down")
                return

            except Exception as exc:
                logger.error(
                    "Stream error (attempt #%d): %s — restarting...",
                    attempt,
                    exc,
                    exc_info=True,
                )

            # Exponential backoff before retry.
            if self._connected:
                delay = min(2 ** (attempt - 1), 60)
                logger.info("Reconnecting in %.1f seconds...", delay)
                await asyncio.sleep(delay)

                # Recreate the streaming client for a fresh connection.
                await self._recreate_stream_client()

    # ── Internal helpers ────────────────────────────────────

    async def _recreate_stream_client(self) -> None:
        """Tear down and recreate the streaming OHLCV client."""
        if self._stream_client:
            try:
                await self._stream_client.__aexit__(None, None, None)
            except Exception:
                pass

        self._stream_client = OHLCV(
            max_attempts=5,
            base_backoff=1.0,
            max_backoff=30.0,
        )
        await self._stream_client.__aenter__()
        logger.info("Streaming client recreated with fresh connection")

    async def _restart_stream(self) -> None:
        """Restart the streaming task after it dies."""
        # Clean up old task.
        if self._stream_task and not self._stream_task.done():
            self._stream_task.cancel()
            try:
                await self._stream_task
            except asyncio.CancelledError:
                pass

        # Recreate the streaming client.
        await self._recreate_stream_client()

        # Start new stream task.
        self._stream_task = asyncio.create_task(
            self._stream_loop(),
            name="tv-stream-loop",
        )
        logger.info("Stream task restarted with fresh connection")

    @staticmethod
    def _bar_to_candle(bar: OHLCVBar) -> Candle:
        """
        Convert a tvkit OHLCVBar to our Candle model.

        Parameters
        ----------
        bar : OHLCVBar
            A tvkit OHLCV bar with timestamp, open, high, low, close.

        Returns
        -------
        Candle
            Our application's candle format with ISO-8601 timestamp.
        """
        # tvkit's bar.timestamp is a Unix timestamp (float).
        dt = datetime.fromtimestamp(float(bar.timestamp), tz=timezone.utc)
        ts_str = dt.strftime("%Y-%m-%d %H:%M:%S")

        return Candle(
            timestamp=ts_str,
            open=round(float(bar.open), 5),
            high=round(float(bar.high), 5),
            low=round(float(bar.low), 5),
            close=round(float(bar.close), 5),
        )
