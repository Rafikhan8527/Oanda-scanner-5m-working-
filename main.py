"""
Sandwich Pattern Scanner — Main entry point.

Runs a continuous event-driven loop that:
    1. Loads configuration from .env
    2. Connects to cTrader Open API via WebSocket
    3. Fetches historical candles for engine warmup
    4. Awaits each closed candle from the live tick stream
    5. Processes each candle through the detection engine
    6. Sends Telegram notifications on pattern detection
    7. Sends a daily heartbeat message
    8. Protects against duplicate signals across restarts
    9. Recovers automatically from connection drops

Architecture:
    cTrader WebSocket → tick stream → candle builder → engine → Telegram
    No polling. Everything is event-driven via asyncio.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import time
from datetime import datetime, timezone

from config import AppConfig, load_config
from engine import process_candle
from models import Signal
from providers import CTraderProvider
from state import IndicatorState
from telegram import send_signal, send_heartbeat
from utils import setup_logging
from telegram_bot import TelegramBot, update_last_candle, update_last_signal  # <-- ADDED


logger = logging.getLogger(__name__)

# Interval for "bot alive" log messages (4 hours).
ALIVE_LOG_INTERVAL = 4 * 3600


# ═══════════════════════════════════════════════════════════
# ━━━ DUPLICATE SIGNAL PROTECTION ━━━
# ═══════════════════════════════════════════════════════════


def _load_last_signal(filepath: str) -> dict | None:
    """
    Load the last sent signal from the JSON state file.

    Returns None if the file doesn't exist or is corrupted.
    """
    try:
        if os.path.exists(filepath):
            with open(filepath, "r", encoding="utf-8") as f:
                return json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Could not read signal state file: %s", exc)
    return None


def _save_last_signal(filepath: str, signal: Signal) -> None:
    """
    Persist the last sent signal to the JSON state file.

    This survives VPS restarts so the same signal is never sent twice.
    """
    data = {
        "timestamp": signal.timestamp,
        "direction": signal.direction.value,
    }
    try:
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4)
    except OSError as exc:
        logger.error("Could not write signal state file: %s", exc)


def _is_duplicate_signal(filepath: str, signal: Signal) -> bool:
    """
    Check whether this signal was already sent.

    Compares timestamp and direction against the persisted state.
    """
    last = _load_last_signal(filepath)
    if last is None:
        return False
    return (
        last.get("timestamp") == signal.timestamp
        and last.get("direction") == signal.direction.value
    )


# ═══════════════════════════════════════════════════════════
# ━━━ DAILY HEARTBEAT ━━━
# ═══════════════════════════════════════════════════════════


class HeartbeatTracker:
    """
    Tracks daily heartbeat timing and signal counts.

    Sends one Telegram heartbeat every 24 hours.
    """

    def __init__(self) -> None:
        self.start_time: float = time.time()
        self.last_heartbeat_date: str = ""
        self.signals_today: int = 0
        self._current_date: str = ""

    def record_signal(self) -> None:
        """Increment today's signal count."""
        self._check_date_rollover()
        self.signals_today += 1

    def should_send_heartbeat(self) -> bool:
        """Return True if a heartbeat should be sent (once per UTC day)."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self.last_heartbeat_date:
            return True
        return False

    def mark_heartbeat_sent(self) -> None:
        """Record that a heartbeat was sent today."""
        self.last_heartbeat_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def get_uptime_hours(self) -> int:
        """Return uptime in whole hours."""
        return int((time.time() - self.start_time) / 3600)

    def _check_date_rollover(self) -> None:
        """Reset signal count on new UTC day."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self._current_date:
            self._current_date = today
            self.signals_today = 0


# ═══════════════════════════════════════════════════════════
# ━━━ WARMUP ━━━
# ═══════════════════════════════════════════════════════════


async def _warmup(
    provider: CTraderProvider,
    config: AppConfig,
    state: IndicatorState,
) -> None:
    """
    Fetch historical candles and process them to initialize state.

    This warms up the candle buffer so the engine is ready to
    detect patterns on the first live candle.
    """
    logger.info(
        "Warming up with %d historical candles for %s (%s)...",
        config.warmup_candles,
        config.ctrader.symbol,
        config.interval,
    )

    candles = await provider.get_warmup_candles(config.warmup_candles)

    # Process all historical candles through the engine.
    # Signals during warmup are logged but NOT sent to Telegram,
    # since they are historical — not live.
    for i, candle in enumerate(candles):
        signal = process_candle(state, candle, config)
        if signal is not None:
            logger.info(
                "Historical signal (warmup bar %d/%d): %s at %s -- not sent",
                i + 1,
                len(candles),
                signal.direction.value,
                signal.timestamp,
            )

    logger.info(
        "Warmup complete. Buffer: %d candles. Last bar: %s",
        state.buffer_len,
        state.last_processed_ts or "N/A",
    )


# ═══════════════════════════════════════════════════════════
# ━━━ EVENT LOOP ━━━
# ═══════════════════════════════════════════════════════════


async def _event_loop(
    provider: CTraderProvider,
    config: AppConfig,
    state: IndicatorState,
    heartbeat: HeartbeatTracker,
) -> None:
    """
    Main event loop — runs until shutdown.

    Awaits each closed candle from the provider (no polling),
    processes it through the engine, and sends Telegram
    notifications on pattern detection.
    """
    logger.info(
        "Entering live event loop for %s (%s)",
        config.ctrader.symbol,
        config.interval,
    )

    last_alive_time = time.time()

    while True:
        try:
            # ── Daily heartbeat check ──
            if heartbeat.should_send_heartbeat():
                # Run sync Telegram call in a thread to avoid blocking.
                await asyncio.to_thread(
                    send_heartbeat,
                    config=config,
                    last_candle_ts=state.last_processed_ts or "N/A",
                    signals_today=heartbeat.signals_today,
                    uptime_hours=heartbeat.get_uptime_hours(),
                )
                heartbeat.mark_heartbeat_sent()

            # ── Bot alive logging (every 4 hours) ──
            if time.time() - last_alive_time >= ALIVE_LOG_INTERVAL:
                logger.info("✅ Bot alive")
                last_alive_time = time.time()

            # Await the next closed candle (blocks until ready).
            candle = await provider.get_next_closed_candle()

            # Store for Telegram commands
            update_last_candle(candle)  # <-- ADDED

            # Run the detection engine.
            detected_signal = process_candle(state, candle, config)

            # Send Telegram notification if a pattern was detected.
            if detected_signal is not None:
                # Store for Telegram commands
                update_last_signal(detected_signal)  # <-- ADDED

                # Duplicate protection: check persisted state.
                if _is_duplicate_signal(config.signal_state_file, detected_signal):
                    logger.info(
                        "Duplicate signal at %s -- already sent, skipping",
                        detected_signal.timestamp,
                    )
                else:
                    sent = await asyncio.to_thread(
                        send_signal, detected_signal, config
                    )
                    if sent:
                        _save_last_signal(config.signal_state_file, detected_signal)
                    heartbeat.record_signal()

        except asyncio.CancelledError:
            logger.info("Event loop cancelled — shutting down")
            break
        except Exception as exc:
            logger.error(
                "Error in event loop (will continue): %s", exc,
                exc_info=True,
            )
            # Brief pause to avoid tight error loops.
            await asyncio.sleep(5)


# ═══════════════════════════════════════════════════════════
# ━━━ ENTRY POINT ━━━
# ═══════════════════════════════════════════════════════════


async def async_main() -> None:
    """Async application entry point."""
    setup_logging(logging.INFO)

    logger.info("=" * 60)
    logger.info("Sandwich Pattern Scanner starting...")
    logger.info("=" * 60)

    # Load configuration.
    config = load_config()

    logger.info("Symbol: %s", config.ctrader.symbol)
    logger.info("Interval: %s (%ds)", config.interval, config.interval_seconds)
    logger.info("cTrader host: %s:%d", config.ctrader.host, config.ctrader.port)
    logger.info("Telegram: %s", "enabled" if config.telegram.enabled else "disabled")
    logger.info(
        "Pattern: multi_doji=%s, max_dojis=%d, same_color=%s",
        config.pattern.enable_multi_doji,
        config.pattern.max_dojis,
        config.pattern.require_same_color,
    )

    # Create indicator state.
    state = IndicatorState.create(
        buffer_size=config.min_buffer_size,
    )

    # Create heartbeat tracker.
    heartbeat = HeartbeatTracker()

    # Start Telegram bot listener for commands
    telegram_bot = TelegramBot(config)      # <-- ADDED
    await telegram_bot.start()               # <-- ADDED

    # Create the market data provider.
    provider = CTraderProvider(config)

    # Register graceful shutdown.
    shutdown_event = asyncio.Event()

    def _signal_handler() -> None:
        logger.info("Shutdown signal received")
        shutdown_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _signal_handler)
        except NotImplementedError:
            # Windows doesn't support add_signal_handler.
            # KeyboardInterrupt will still work via CancelledError.
            pass

    # Connect to cTrader.
    retry_delay = 5
    while not shutdown_event.is_set():
        try:
            await provider.connect()
            break
        except Exception as exc:
            logger.error(
                "Connection failed: %s — retrying in %ds", exc, retry_delay
            )
            await asyncio.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 60)

    if shutdown_event.is_set():
        return

    try:
        # Warmup with historical data.
        retry_delay = 10
        while not shutdown_event.is_set():
            try:
                await _warmup(provider, config, state)
                break
            except Exception as exc:
                logger.error(
                    "Warmup failed: %s — retrying in %ds", exc, retry_delay
                )
                await asyncio.sleep(retry_delay)

        if shutdown_event.is_set():
            return

        # Enter live event loop.
        event_task = asyncio.create_task(
            _event_loop(provider, config, state, heartbeat),
            name="event-loop",
        )

        # Wait for shutdown signal or task completion.
        shutdown_wait = asyncio.create_task(shutdown_event.wait())
        done, pending = await asyncio.wait(
            {event_task, shutdown_wait},
            return_when=asyncio.FIRST_COMPLETED,
        )

        # Cancel remaining tasks.
        for task in pending:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    finally:
        # Stop Telegram bot listener
        await telegram_bot.stop()              # <-- ADDED
        # Graceful disconnect.
        await provider.disconnect()
        logger.info("Sandwich Pattern Scanner stopped")


def main() -> None:
    """Synchronous wrapper for the async entry point with auto‑restart."""
    while True:
        try:
            asyncio.run(async_main())
            # If async_main returns normally (e.g., shutdown), break the loop.
            break
        except KeyboardInterrupt:
            logger.info("Shutdown requested — exiting gracefully")
            break
        except Exception as e:
            logger.critical(
                "Unhandled fatal exception in main loop: %s — restarting in 10 seconds",
                e,
                exc_info=True,
            )
            time.sleep(10)


if __name__ == "__main__":
    main()