"""
Configuration for the Sandwich Pattern Scanner.

All pattern parameters match the Pine Script inputs exactly.
Application settings are loaded from environment variables.
"""

from __future__ import annotations

import os
import logging
from dataclasses import dataclass, field
from typing import Optional

from dotenv import load_dotenv


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PatternConfig:
    """
    Pattern detection parameters — exact mirror of Pine Script inputs.

    Every default value matches the Pine Script indicator defaults.
    """

    # ── Pattern Settings ──
    doji_wick_pct: float = 60.0
    momentum_wick_pct: float = 20.0
    hammer_lower_wick_min: float = 42.0
    hammer_upper_wick_max: float = 28.5
    sstar_upper_wick_min: float = 42.0
    sstar_lower_wick_max: float = 28.5
    c1_max_wick_pct: float = 40.0

    # ── Multi-Doji ──
    enable_multi_doji: bool = True
    max_dojis: int = 4

    # ── Color & Probability ──
    require_same_color: bool = False


@dataclass(frozen=True)
class TelegramConfig:
    """Telegram bot notification settings."""

    bot_token: str = ""
    chat_id: str = ""
    enabled: bool = False


@dataclass(frozen=True)
class TwelveDataConfig:
    """Twelve Data API settings (DEPRECATED — replaced by cTrader)."""

    api_key: str = ""
    base_url: str = "https://api.twelvedata.com"


@dataclass(frozen=True)
class CTraderConfig:
    """cTrader Open API connection settings.

    Credentials (client_id, client_secret, account_id) are loaded
    from environment variables. OAuth tokens (access_token,
    refresh_token) live in a separate JSON file (``token_file``)
    because they rotate on every refresh.
    """

    client_id: str = ""
    client_secret: str = ""
    account_id: int = 0
    host: str = "demo.ctraderapi.com"
    port: int = 5036
    symbol: str = "XAUUSD"
    token_file: str = "tokens.json"


@dataclass(frozen=True)
class AppConfig:
    """Top-level application configuration."""

    ticker: str = "EUR/USD"
    interval: str = "5min"
    interval_seconds: int = 300  # 5 minutes

    pattern: PatternConfig = field(default_factory=PatternConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    twelve_data: TwelveDataConfig = field(default_factory=TwelveDataConfig)
    ctrader: CTraderConfig = field(default_factory=CTraderConfig)

    # How many historical candles to fetch on startup for warmup.
    warmup_candles: int = 100

    # Seconds to wait after candle close before fetching (data availability).
    # 20 seconds gives data providers enough time to publish completed candles.
    fetch_delay_seconds: int = 20

    # Path to the JSON file used for duplicate signal protection.
    # Persists the last sent signal so restarts don't re-send.
    signal_state_file: str = "last_signal.json"

    @property
    def min_buffer_size(self) -> int:
        """Minimum candle buffer size for pattern detection."""
        return self.pattern.max_dojis + 2  # max lookback index + 1


def load_config(env_path: Optional[str] = None) -> AppConfig:
    """
    Load configuration from environment variables.

    Parameters
    ----------
    env_path : str, optional
        Path to .env file. Defaults to '.env' in current directory.

    Returns
    -------
    AppConfig
        Fully populated configuration object.
    """
    load_dotenv(dotenv_path=env_path)

    telegram_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat = os.getenv("TELEGRAM_CHAT_ID", "")

    config = AppConfig(
        ticker=os.getenv("TICKER", "EUR/USD"),
        interval=os.getenv("INTERVAL", "5min"),
        interval_seconds=int(os.getenv("INTERVAL_SECONDS", "300")),
        pattern=PatternConfig(
            doji_wick_pct=float(os.getenv("DOJI_WICK_PCT", "60.0")),
            momentum_wick_pct=float(os.getenv("MOMENTUM_WICK_PCT", "20.0")),
            hammer_lower_wick_min=float(os.getenv("HAMMER_LOWER_WICK_MIN", "42.0")),
            hammer_upper_wick_max=float(os.getenv("HAMMER_UPPER_WICK_MAX", "28.5")),
            sstar_upper_wick_min=float(os.getenv("SSTAR_UPPER_WICK_MIN", "42.0")),
            sstar_lower_wick_max=float(os.getenv("SSTAR_LOWER_WICK_MAX", "28.5")),
            c1_max_wick_pct=float(os.getenv("C1_MAX_WICK_PCT", "40.0")),
            enable_multi_doji=os.getenv("ENABLE_MULTI_DOJI", "true").lower() == "true",
            max_dojis=int(os.getenv("MAX_DOJIS", "4")),
            require_same_color=os.getenv("REQUIRE_SAME_COLOR", "false").lower() == "true",
        ),
        telegram=TelegramConfig(
            bot_token=telegram_token,
            chat_id=telegram_chat,
            enabled=bool(telegram_token and telegram_chat),
        ),
        twelve_data=TwelveDataConfig(
            api_key=os.getenv("TWELVE_DATA_API_KEY", ""),
            base_url=os.getenv("TWELVE_DATA_BASE_URL", "https://api.twelvedata.com"),
        ),
        ctrader=CTraderConfig(
            client_id=os.getenv("CTRADER_CLIENT_ID", ""),
            client_secret=os.getenv("CTRADER_CLIENT_SECRET", ""),
            account_id=int(os.getenv("CTRADER_ACCOUNT_ID", "0")),
            host=os.getenv("CTRADER_HOST", "demo.ctraderapi.com"),
            port=int(os.getenv("CTRADER_PORT", "5036")),
            symbol=os.getenv("CTRADER_SYMBOL", "XAUUSD"),
            token_file=os.getenv("CTRADER_TOKEN_FILE", "tokens.json"),
        ),
        warmup_candles=int(os.getenv("WARMUP_CANDLES", "100")),
        fetch_delay_seconds=int(os.getenv("FETCH_DELAY_SECONDS", "20")),
        signal_state_file=os.getenv("SIGNAL_STATE_FILE", "last_signal.json"),
    )

    if not config.ctrader.client_id or not config.ctrader.client_secret:
        logger.warning("CTRADER_CLIENT_ID/SECRET not set — connection will fail")
    if not config.ctrader.account_id:
        logger.warning("CTRADER_ACCOUNT_ID not set — authentication will fail")
    if not config.telegram.enabled:
        logger.warning("Telegram not configured — signals will only be logged")

    return config
