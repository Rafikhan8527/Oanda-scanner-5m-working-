"""
Market data providers package.

Exposes the abstract provider interface and the concrete cTrader
implementation. The engine imports only from this package — it
never knows which provider is supplying candles.
"""

from providers.base import MarketDataProvider
from providers.ctrader_provider import CTraderProvider

__all__ = [
    "MarketDataProvider",
    "CTraderProvider",
]
