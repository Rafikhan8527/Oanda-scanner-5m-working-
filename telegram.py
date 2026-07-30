"""
Telegram notification sender.

Sends pattern detection alerts and daily heartbeat messages
via the Telegram Bot HTTP API.
Uses raw ``requests`` calls — no heavy framework dependency.
"""

from __future__ import annotations

import logging

import requests

from config import AppConfig
from models import Signal, SignalDirection


logger = logging.getLogger(__name__)

# Telegram API timeout in seconds.
_TIMEOUT = 10

# Maximum retry attempts for transient errors.
_MAX_RETRIES = 3


def _send_message(text: str, config: AppConfig) -> bool:
    """
    Send a message to Telegram.

    Parameters
    ----------
    text : str
        HTML-formatted message body.
    config : AppConfig
        Application configuration (contains Telegram credentials).

    Returns
    -------
    bool
        True if the message was sent successfully, False otherwise.
    """
    if not config.telegram.enabled:
        logger.info("Telegram disabled -- message not sent")
        return False

    url = (
        f"https://api.telegram.org/bot{config.telegram.bot_token}/sendMessage"
    )
    payload = {
        "chat_id": config.telegram.chat_id,
        "text": text,
        "parse_mode": "HTML",
    }

    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            resp = requests.post(url, json=payload, timeout=_TIMEOUT)
            if resp.status_code == 200:
                data = resp.json()
                if data.get("ok"):
                    logger.info("Telegram message sent successfully")
                    return True
                else:
                    logger.error(
                        "Telegram API returned ok=false: %s", data
                    )
            else:
                logger.warning(
                    "Telegram HTTP %d on attempt %d/%d: %s",
                    resp.status_code,
                    attempt,
                    _MAX_RETRIES,
                    resp.text[:200],
                )
        except requests.RequestException as exc:
            logger.warning(
                "Telegram request failed (attempt %d/%d): %s",
                attempt,
                _MAX_RETRIES,
                exc,
            )

    logger.error("Failed to send Telegram message after %d attempts", _MAX_RETRIES)
    return False


def _format_signal_message(signal: Signal, interval: str) -> str:
    """
    Format a signal into a clean Telegram notification.

    Example bullish:
        🟢 GOLD 5M
        Bullish Sandwich Pattern Detected

    Example bearish:
        🔴 GOLD 5M
        Bearish Sandwich Pattern Detected
    """
    if signal.direction == SignalDirection.BULL:
        emoji = "\U0001f7e2"  # green circle
        direction = "Bullish"
    else:
        emoji = "\U0001f534"  # red circle
        direction = "Bearish"

    # Convert interval string to display format (e.g. "5min" -> "5M").
    interval_display = interval.upper().replace("MIN", "M")

    return (
        f"{emoji} <b>{signal.ticker} {interval_display}</b>\n"
        f"\n"
        f"{direction} Sandwich Pattern Detected"
    )


def send_signal(signal: Signal, config: AppConfig) -> bool:
    """
    Send a pattern detection notification to Telegram.

    Parameters
    ----------
    signal : Signal
        The detected sandwich pattern signal.
    config : AppConfig
        Application configuration.

    Returns
    -------
    bool
        True if the message was sent successfully, False otherwise.
    """
    text = _format_signal_message(signal, config.interval)
    return _send_message(text, config)


def send_heartbeat(
    config: AppConfig,
    last_candle_ts: str,
    signals_today: int,
    uptime_hours: int,
) -> bool:
    """
    Send a daily heartbeat message to Telegram.

    This allows monitoring that the VPS is alive even if no
    patterns have occurred.

    Parameters
    ----------
    config : AppConfig
        Application configuration.
    last_candle_ts : str
        Timestamp of the last processed candle.
    signals_today : int
        Number of signals detected in the current day.
    uptime_hours : int
        Hours since the application started.

    Returns
    -------
    bool
        True if the message was sent successfully, False otherwise.
    """
    text = (
        "\U0001f7e2 <b>Sandwich Scanner Running</b>\n"
        "\n"
        "<b>Status:</b>\n"
        "Healthy\n"
        "\n"
        f"<b>Ticker:</b>\n"
        f"{config.ticker}\n"
        "\n"
        "<b>Timeframe:</b>\n"
        f"{config.interval.replace('min', ' Minutes')}\n"
        "\n"
        "<b>Last Processed Candle:</b>\n"
        f"{last_candle_ts}\n"
        "\n"
        "<b>Signals Today:</b>\n"
        f"{signals_today}\n"
        "\n"
        "<b>Uptime:</b>\n"
        f"{uptime_hours} Hours"
    )
    return _send_message(text, config)


def send_alert(text: str, config: AppConfig) -> bool:
    """
    Send a generic alert message to Telegram (e.g., connection lost/restored).

    Parameters
    ----------
    text : str
        Plain or HTML-formatted message body.
    config : AppConfig
        Application configuration.

    Returns
    -------
    bool
        True if sent successfully, False otherwise.
    """
    return _send_message(text, config)