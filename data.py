"""
Data layer (DEPRECATED).

This module previously contained the Twelve Data REST API client.
It has been replaced by the ``providers`` package which uses the
cTrader Open API with live WebSocket streaming.

Migration guide:
    Old:  from data import fetch_candles, fetch_latest_candles
    New:  from providers import CTraderProvider

    Old:  candles = fetch_candles(config)
    New:  candles = await provider.get_warmup_candles(count)

    Old:  latest = fetch_latest_candles(config, count=2)
    New:  candle = await provider.get_next_closed_candle()

This file is kept for reference only. It is not imported by any
active module.
"""

from __future__ import annotations

import warnings

warnings.warn(
    "data.py is deprecated. Use providers.CTraderProvider instead.",
    DeprecationWarning,
    stacklevel=2,
)
