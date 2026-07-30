"""
Low-level WebSocket client for the cTrader Open API.

Manages the full lifecycle of a cTrader JSON WebSocket connection:
    - Connect to ``wss://<host>:<port>`` (JSON protocol, port 5036)
    - Application authentication (payloadType 2100)
    - Account authentication (payloadType 2102)
    - Symbol resolution (payloadType 2114 → 2115)
    - Symbol metadata fetch (payloadType 2116 → 2117)
    - Spot price subscription (payloadType 2127)
    - Heartbeat handling (payloadType 51)
    - Historical trendbar fetch (payloadType 2137 → 2138)
    - Automatic reconnection with exponential backoff
    - Message dispatch via callbacks

This module is purely a transport layer. It does not interpret
tick data or build candles — that is the candle builder's job.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

import websockets
import websockets.exceptions

from models import Candle


logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════
# ━━━ PAYLOAD TYPE CONSTANTS ━━━
# ═══════════════════════════════════════════════════════════

class PayloadType:
    """cTrader Open API payload type constants (JSON protocol)."""

    # Heartbeat
    HEARTBEAT_EVENT = 51

    # Application auth
    APP_AUTH_REQ = 2100
    APP_AUTH_RES = 2101

    # Account auth
    ACCOUNT_AUTH_REQ = 2102
    ACCOUNT_AUTH_RES = 2103

    # Symbols
    SYMBOLS_LIST_REQ = 2114
    SYMBOLS_LIST_RES = 2115
    SYMBOL_BY_ID_REQ = 2116
    SYMBOL_BY_ID_RES = 2117

    # Spot subscription
    SUBSCRIBE_SPOTS_REQ = 2127
    SUBSCRIBE_SPOTS_RES = 2128
    SPOT_EVENT = 2131

    # Trendbars (historical)
    GET_TRENDBARS_REQ = 2137
    GET_TRENDBARS_RES = 2138

    # Error
    ERROR_RES = 2142

    # Account list
    GET_ACCOUNTS_REQ = 2149
    GET_ACCOUNTS_RES = 2150


# ═══════════════════════════════════════════════════════════
# ━━━ RECONNECTION CONFIG ━━━
# ═══════════════════════════════════════════════════════════

@dataclass(frozen=True)
class ReconnectConfig:
    """Exponential backoff settings for WebSocket reconnection."""

    initial_delay: float = 1.0
    max_delay: float = 60.0
    multiplier: float = 2.0


# ═══════════════════════════════════════════════════════════
# ━━━ STREAM CLIENT ━━━
# ═══════════════════════════════════════════════════════════

# Type alias for spot event callbacks.
SpotCallback = Callable[[dict[str, Any]], Awaitable[None]]


class CTraderStream:
    """
    Async WebSocket client for the cTrader Open API (JSON protocol).

    Handles connection management, authentication handshake, symbol
    resolution, spot subscription, and heartbeat keepalive.

    Parameters
    ----------
    host : str
        cTrader API host (e.g. ``demo.ctraderapi.com``).
    port : int
        JSON protocol port (5036).
    client_id : str
        Application client ID.
    client_secret : str
        Application client secret.
    account_id : int
        cTrader trader account ID (ctidTraderAccountId).
    access_token : str
        OAuth access token (refreshed externally by CTraderAuth).
    reconnect : ReconnectConfig
        Reconnection backoff settings.
    """

    def __init__(
        self,
        host: str,
        port: int,
        client_id: str,
        client_secret: str,
        account_id: int,
        access_token: str,
        reconnect: ReconnectConfig | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._client_id = client_id
        self._client_secret = client_secret
        self._account_id = account_id
        self._access_token = access_token
        self._reconnect_cfg = reconnect or ReconnectConfig()

        self._ws: Optional[websockets.WebSocketClientProtocol] = None
        self._running = False
        self._listen_task: Optional[asyncio.Task[None]] = None

        # Pending request futures keyed by clientMsgId.
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}

        # Callback for spot events.
        self._spot_callback: Optional[SpotCallback] = None

        # Cached symbol metadata.
        self._symbol_digits: dict[int, int] = {}

        # Event to signal that the WebSocket connection has been lost.
        self._disconnected = asyncio.Event()

    # ── Public API ──────────────────────────────────────────

    def update_access_token(self, token: str) -> None:
        """Update the access token after a refresh."""
        self._access_token = token

    def set_spot_callback(self, callback: SpotCallback) -> None:
        """Register a callback for incoming spot events."""
        self._spot_callback = callback

    @property
    def disconnected_event(self) -> asyncio.Event:
        """Event that is set when the WebSocket connection is lost."""
        return self._disconnected

    async def connect(self) -> None:
        """
        Establish WebSocket connection and authenticate.

        Performs the full handshake:
            1. WebSocket connect
            2. Application auth (2100)
            3. Account auth (2102)

        Starts the background listener task.
        """
        uri = f"wss://{self._host}:{self._port}"
        logger.info("Connecting to %s", uri)

        self._ws = await websockets.connect(
            uri,
            ping_interval=10,
            ping_timeout=30,
            close_timeout=5,
        )
        self._running = True
        logger.info("WebSocket connected to %s", uri)

        # Start listening before sending auth (so we can receive responses).
        self._listen_task = asyncio.create_task(
            self._listen_loop(), name="ctrader-listen"
        )

        # Application auth.
        await self._authenticate_app()

        # Account auth.
        await self._authenticate_account()

        logger.info("cTrader authentication complete")

    async def disconnect(self) -> None:
        """Gracefully close the connection."""
        self._running = False

        if self._listen_task and not self._listen_task.done():
            self._listen_task.cancel()
            try:
                await self._listen_task
            except asyncio.CancelledError:
                pass

        if self._ws:
            await self._ws.close()
            self._ws = None

        logger.info("cTrader WebSocket disconnected")

    async def resolve_symbol_id(self, symbol_name: str) -> int:
        """
        Resolve a human-readable symbol name to its numeric ID.

        Parameters
        ----------
        symbol_name : str
            Symbol name (e.g. ``"XAUUSD"``).

        Returns
        -------
        int
            The broker-specific symbol ID.

        Raises
        ------
        RuntimeError
            If the symbol is not found.
        """
        response = await self._send_request(
            PayloadType.SYMBOLS_LIST_REQ,
            {"ctidTraderAccountId": self._account_id},
        )

        payload = response.get("payload", {})
        symbols = payload.get("symbol", [])

        for sym in symbols:
            name = sym.get("symbolName", "")
            if name.upper() == symbol_name.upper():
                symbol_id = sym.get("symbolId", 0)
                logger.info(
                    "Resolved symbol '%s' → ID %d", symbol_name, symbol_id
                )
                return symbol_id

        raise RuntimeError(
            f"Symbol '{symbol_name}' not found. "
            f"Available symbols: {[s.get('symbolName') for s in symbols[:20]]}..."
        )

    async def fetch_symbol_digits(self, symbol_id: int) -> int:
        """
        Fetch the number of decimal digits for price normalization.

        Parameters
        ----------
        symbol_id : int
            The symbol ID to look up.

        Returns
        -------
        int
            Number of decimal digits (e.g. 5 for EURUSD, 2 for XAUUSD).
        """
        if symbol_id in self._symbol_digits:
            return self._symbol_digits[symbol_id]

        response = await self._send_request(
            PayloadType.SYMBOL_BY_ID_REQ,
            {
                "ctidTraderAccountId": self._account_id,
                "symbolId": [symbol_id],
            },
        )

        payload = response.get("payload", {})
        symbols = payload.get("symbol", [])

        if symbols:
            digits = symbols[0].get("digits", 5)
            self._symbol_digits[symbol_id] = digits
            logger.info("Symbol %d has %d digits", symbol_id, digits)
            return digits

        logger.warning("Could not fetch digits for symbol %d — defaulting to 5", symbol_id)
        self._symbol_digits[symbol_id] = 5
        return 5

    async def subscribe_spots(self, symbol_id: int) -> None:
        """
        Subscribe to live spot price updates for a symbol.

        Parameters
        ----------
        symbol_id : int
            The symbol ID to subscribe to.
        """
        await self._send_request(
            PayloadType.SUBSCRIBE_SPOTS_REQ,
            {
                "ctidTraderAccountId": self._account_id,
                "symbolId": [symbol_id],
            },
        )
        logger.info("Subscribed to spot prices for symbol %d", symbol_id)

    async def fetch_trendbars(
        self,
        symbol_id: int,
        period: int,
        from_ts: int,
        to_ts: int,
    ) -> list[dict[str, Any]]:
        """
        Fetch historical trendbars (OHLC candles).

        Parameters
        ----------
        symbol_id : int
            The symbol ID.
        period : int
            Trendbar period enum (1=M1, 2=M2, 3=M5, 4=M10, etc.).
        from_ts : int
            Start timestamp in milliseconds.
        to_ts : int
            End timestamp in milliseconds.

        Returns
        -------
        list[dict]
            Raw trendbar dicts from the API response.
        """
        response = await self._send_request(
            PayloadType.GET_TRENDBARS_REQ,
            {
                "ctidTraderAccountId": self._account_id,
                "symbolId": symbol_id,
                "period": period,
                "fromTimestamp": from_ts,
                "toTimestamp": to_ts,
            },
        )

        payload = response.get("payload", {})
        bars = payload.get("trendbar", [])
        logger.info("Fetched %d historical trendbars", len(bars))
        return bars

    async def reconnect(self) -> None:
        """
        Reconnect with exponential backoff.

        Called when the connection drops. Retries indefinitely
        with increasing delays until successful.
        """
        cfg = self._reconnect_cfg
        delay = cfg.initial_delay

        while True:
            logger.info(
                "Reconnecting in %.1f seconds...", delay
            )
            await asyncio.sleep(delay)

            try:
                await self.connect()
                logger.info("Reconnection successful")
                return
            except Exception as exc:
                logger.warning("Reconnection failed: %s", exc)
                delay = min(delay * cfg.multiplier, cfg.max_delay)

    # ── Authentication ──────────────────────────────────────

    async def _authenticate_app(self) -> None:
        """Send ProtoOAApplicationAuthReq (2100)."""
        await self._send_request(
            PayloadType.APP_AUTH_REQ,
            {
                "clientId": self._client_id,
                "clientSecret": self._client_secret,
            },
        )
        logger.info("Application authenticated")

    async def _authenticate_account(self) -> None:
        """Send ProtoOAAccountAuthReq (2102)."""
        await self._send_request(
            PayloadType.ACCOUNT_AUTH_REQ,
            {
                "ctidTraderAccountId": self._account_id,
                "accessToken": self._access_token,
            },
        )
        logger.info("Account %d authenticated", self._account_id)

    # ── Message transport ───────────────────────────────────

    async def _send_request(
        self,
        payload_type: int,
        payload: dict[str, Any],
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        """
        Send a request and wait for the matching response.

        Parameters
        ----------
        payload_type : int
            The payloadType integer.
        payload : dict
            The payload body.
        timeout : float
            Seconds to wait for a response.

        Returns
        -------
        dict
            The full response message.

        Raises
        ------
        RuntimeError
            If the response is an error or times out.
        """
        if self._ws is None:
            raise RuntimeError("WebSocket not connected")

        msg_id = str(uuid.uuid4())[:8]
        message = {
            "clientMsgId": msg_id,
            "payloadType": payload_type,
            "payload": payload,
        }

        # Create a future for the response.
        future: asyncio.Future[dict[str, Any]] = asyncio.get_event_loop().create_future()
        self._pending[msg_id] = future

        raw = json.dumps(message)
        await self._ws.send(raw)
        logger.debug("Sent [%d] msgId=%s", payload_type, msg_id)

        try:
            response = await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            self._pending.pop(msg_id, None)
            raise RuntimeError(
                f"Request timed out (payloadType={payload_type}, msgId={msg_id})"
            )

        # Check for error response.
        resp_type = response.get("payloadType", 0)
        if resp_type == PayloadType.ERROR_RES:
            error_payload = response.get("payload", {})
            raise RuntimeError(
                f"cTrader API error: "
                f"code={error_payload.get('errorCode', 'UNKNOWN')}, "
                f"description={error_payload.get('description', 'no description')}"
            )

        return response

    async def _send_raw(self, message: dict[str, Any]) -> None:
        """Send a raw JSON message without waiting for a response."""
        if self._ws is None:
            return
        raw = json.dumps(message)
        await self._ws.send(raw)

    # ── Listener loop ───────────────────────────────────────

    async def _listen_loop(self) -> None:
        """
        Background task that receives and dispatches all messages.

        Routes messages based on payloadType:
            - Heartbeats → respond with heartbeat
            - Spot events → invoke spot callback
            - Responses with clientMsgId → resolve pending futures
            - Errors → resolve pending futures (caller handles)
        """
        assert self._ws is not None

        try:
            async for raw in self._ws:
                if not self._running:
                    break

                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    logger.warning("Received non-JSON message: %s", raw[:100])
                    continue

                payload_type = message.get("payloadType", 0)

                # Heartbeat — respond immediately.
                if payload_type == PayloadType.HEARTBEAT_EVENT:
                    await self._send_raw({"payloadType": PayloadType.HEARTBEAT_EVENT})
                    continue

                # Spot event — dispatch to callback.
                if payload_type == PayloadType.SPOT_EVENT:
                    if self._spot_callback:
                        try:
                            await self._spot_callback(message)
                        except Exception as exc:
                            logger.error("Spot callback error: %s", exc)
                    continue

                # Response to a pending request.
                msg_id = message.get("clientMsgId", "")
                if msg_id and msg_id in self._pending:
                    future = self._pending.pop(msg_id)
                    if not future.done():
                        future.set_result(message)
                    continue

                # Error response (may or may not have a clientMsgId).
                if payload_type == PayloadType.ERROR_RES:
                    error_payload = message.get("payload", {})
                    logger.error(
                        "cTrader error event: code=%s, desc=%s",
                        error_payload.get("errorCode", "UNKNOWN"),
                        error_payload.get("description", ""),
                    )
                    # Try to resolve any pending future with this error.
                    if msg_id and msg_id in self._pending:
                        future = self._pending.pop(msg_id)
                        if not future.done():
                            future.set_result(message)
                    continue

                logger.debug(
                    "Unhandled message type %d: %s",
                    payload_type,
                    str(message)[:200],
                )

        except websockets.exceptions.ConnectionClosed as exc:
            logger.warning("WebSocket connection closed: %s", exc)
            self._disconnected.set()
        except asyncio.CancelledError:
            logger.debug("Listen loop cancelled")
        except Exception as exc:
            logger.error("Listen loop error: %s", exc, exc_info=True)
        finally:
            # Cancel all pending futures.
            for msg_id, future in self._pending.items():
                if not future.done():
                    future.set_exception(
                        ConnectionError("WebSocket disconnected")
                    )
            self._pending.clear()