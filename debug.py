"""
Candle display formatter — observe-only presentation layer.

Formats completed candle data for the terminal log, showing:
    - Candle interval in both UTC and PKT (UTC+5)
    - OHLC values formatted to symbol precision
    - Tick count
    - Which candle is now being built

This module has NO side effects:
    - Does not modify candles.
    - Does not interact with the engine, patterns, or Telegram.
    - Does not reconstruct or duplicate any data.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from models import Candle


logger = logging.getLogger(__name__)

# Pakistan Standard Time (UTC+5).
_PKT = timezone(timedelta(hours=5))


def log_candle_closed(
    candle: Candle,
    digits: int,
    interval_seconds: int = 300,
    tick_count: int = 0,
) -> None:
    """
    Log a completed candle summary with interval and timezone info.

    Outputs the candle's time range in both UTC and PKT,
    OHLC values, tick count, and the next candle being built.

    Parameters
    ----------
    candle : Candle
        The completed candle (already finalized by the builder).
    digits : int
        Number of decimal places for price formatting,
        sourced from the symbol's metadata (e.g. 2 for XAUUSD).
    interval_seconds : int
        Candle duration in seconds (e.g. 300 for 5-minute candles).
    tick_count : int
        Number of ticks that were aggregated into this candle.
    """
    # Parse the candle's UTC timestamp and compute interval boundaries.
    utc_start = datetime.strptime(candle.timestamp, "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=timezone.utc
    )
    utc_end = utc_start + timedelta(seconds=interval_seconds)
    utc_next_end = utc_end + timedelta(seconds=interval_seconds)

    # Convert to PKT (UTC+5).
    pkt_start = utc_start.astimezone(_PKT)
    pkt_end = utc_end.astimezone(_PKT)

    # Time format — HH:MM only for compactness.
    tfmt = "%H:%M"

    # Price format based on symbol digits.
    pfmt = f"{{:.{digits}f}}"

    # Interval label (e.g. "5M").
    interval_min = interval_seconds // 60

    sep = "══════════════════════════════════════"

    lines = [
        "",
        sep,
        f"🟢 {interval_min}M Candle Closed",
        "",
        "Interval:",
        f"{utc_start.strftime(tfmt)} → {utc_end.strftime(tfmt)} UTC",
        f"{pkt_start.strftime(tfmt)} → {pkt_end.strftime(tfmt)} PKT",
        "",
        "OHLC",
        f"O  {pfmt.format(candle.open)}",
        f"H  {pfmt.format(candle.high)}",
        f"L  {pfmt.format(candle.low)}",
        f"C  {pfmt.format(candle.close)}",
        "",
        f"Ticks: {tick_count}",
        "",
        "⏳ Now building:",
        f"{utc_end.strftime(tfmt)} → {utc_next_end.strftime(tfmt)} UTC",
        sep,
    ]

    logger.info("\n".join(lines))
