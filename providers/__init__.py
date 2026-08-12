"""
Market data providers package.

Exposes the abstract provider interface and concrete implementations.
The engine imports only from this package — it never knows which
provider is supplying candles.
"""

from providers.base import MarketDataProvider
from providers.ctrader_provider import CTraderProvider
from providers.tradingview_provider import TradingViewProvider

__all__ = [
    "MarketDataProvider",
    "CTraderProvider",
    "TradingViewProvider",
]
