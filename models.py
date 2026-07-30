"""
Data models for the Sandwich Pattern Scanner.

Defines the core value types used throughout the application:
candle data, signal output, and direction enum.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class SignalDirection(Enum):
    """Direction of a detected sandwich pattern signal."""

    BULL = "BULL"
    BEAR = "BEAR"


class PatternType(Enum):
    """Whether the signal came from standard 3-candle or multi-doji detection."""

    STANDARD = "STANDARD"
    MULTI_DOJI = "MULTI_DOJI"


@dataclass(frozen=True, slots=True)
class Candle:
    """
    A single completed OHLC candle.

    All fields are required. Timestamp is an ISO-8601 string
    as returned by the data provider.
    """

    timestamp: str
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True, slots=True)
class Signal:
    """
    A detected sandwich pattern signal.

    Contains pattern detection metadata for notifications.
    """

    direction: SignalDirection
    pattern_type: PatternType
    timestamp: str
    ticker: str
