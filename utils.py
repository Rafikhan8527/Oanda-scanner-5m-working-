"""
Utility functions: logging setup and timing helpers.
"""

from __future__ import annotations

import logging
import logging.handlers
import time
from datetime import datetime, timezone


def setup_logging(level: int = logging.INFO) -> None:
    """
    Configure application-wide logging.

    Format includes timestamp, level, logger name, and message.
    Logs are written to console and to a rotating log file (daily rotation).
    """
    # Configure console logging.
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Add a rotating file handler (daily rotation at midnight, keep 30 backups).
    root_logger = logging.getLogger()
    # Remove any existing file handlers to avoid duplicates if called multiple times.
    for handler in root_logger.handlers[:]:
        if isinstance(handler, logging.handlers.TimedRotatingFileHandler):
            root_logger.removeHandler(handler)

    log_file = "scanner.log"
    file_handler = logging.handlers.TimedRotatingFileHandler(
        log_file,
        when="midnight",
        interval=1,
        backupCount=30,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)


def seconds_until_next_boundary(interval_seconds: int) -> float:
    """
    Calculate seconds remaining until the next candle boundary.

    For a 5-minute interval (300s), boundaries occur at
    :00, :05, :10, :15, etc.

    Parameters
    ----------
    interval_seconds : int
        Candle interval in seconds (e.g. 300 for 5min).

    Returns
    -------
    float
        Seconds until next boundary.
    """
    now = time.time()
    elapsed = now % interval_seconds
    remaining = interval_seconds - elapsed
    # Avoid returning 0 or negative due to float precision.
    return max(remaining, 0.1)


def wait_for_next_candle(interval_seconds: int, fetch_delay: int) -> None:
    """
    Sleep until the next candle boundary plus a fetch delay.

    The fetch delay gives the data provider time to make the
    completed candle available.

    Parameters
    ----------
    interval_seconds : int
        Candle interval in seconds.
    fetch_delay : int
        Additional seconds to wait after the boundary.
    """
    logger = logging.getLogger(__name__)

    remaining = seconds_until_next_boundary(interval_seconds)
    total_wait = remaining + fetch_delay

    next_time = datetime.now(timezone.utc).timestamp() + total_wait
    next_dt = datetime.fromtimestamp(next_time, tz=timezone.utc)
    logger.info(
        "Waiting %.0f seconds for next candle (boundary + %ds delay). "
        "Next fetch at ~%s UTC",
        total_wait,
        fetch_delay,
        next_dt.strftime("%H:%M:%S"),
    )

    time.sleep(total_wait)