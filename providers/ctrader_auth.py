"""
cTrader OAuth token management.

Handles the complete token lifecycle:
    - Load tokens from ``tokens.json`` (never from ``.env``)
    - Refresh tokens via the cTrader token endpoint
    - Persist rotated tokens back to ``tokens.json``
    - Provide a valid access token on demand

Credentials (client_id, client_secret, account_id) come from ``.env``.
Tokens (access_token, refresh_token, expiry) live exclusively in
``tokens.json`` because refresh tokens rotate on every refresh.

The initial token pair must be obtained manually via the cTrader
OAuth authorization code flow (one-time browser-based step).
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import aiohttp


logger = logging.getLogger(__name__)

# cTrader OAuth token endpoint.
_TOKEN_URL = "https://openapi.ctrader.com/apps/token"

# Refresh the token this many seconds before actual expiry.
# Provides a safety buffer against clock drift and network latency.
_REFRESH_BUFFER_SECONDS = 3600  # 1 hour


@dataclass
class TokenData:
    """
    In-memory representation of OAuth tokens.

    Attributes
    ----------
    access_token : str
        Current access token for API authentication.
    refresh_token : str
        Token used to obtain a new access token when the current one expires.
    expires_at : float
        Unix timestamp when the access token expires.
    """

    access_token: str
    refresh_token: str
    expires_at: float

    @property
    def is_expired(self) -> bool:
        """Return True if the token needs refreshing (including buffer)."""
        return time.time() >= (self.expires_at - _REFRESH_BUFFER_SECONDS)


class CTraderAuth:
    """
    OAuth token manager for the cTrader Open API.

    Loads and persists tokens from/to a JSON file. Refreshes
    automatically when expired. Never touches ``.env``.

    Parameters
    ----------
    client_id : str
        cTrader application client ID (from ``.env``).
    client_secret : str
        cTrader application client secret (from ``.env``).
    token_file : str
        Path to the JSON file for token persistence.
        Defaults to ``tokens.json`` in the working directory.
    """

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        token_file: str = "tokens.json",
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._token_file = Path(token_file)
        self._tokens: Optional[TokenData] = None

    # ── Public API ──────────────────────────────────────────

    async def get_valid_token(self) -> str:
        """
        Return a valid access token, refreshing if necessary.

        Returns
        -------
        str
            A valid access token.

        Raises
        ------
        RuntimeError
            If tokens cannot be loaded or refreshed.
        """
        if self._tokens is None:
            self._load_tokens()

        assert self._tokens is not None  # Guaranteed by _load_tokens.

        if self._tokens.is_expired:
            logger.info("Access token expired or nearing expiry — refreshing")
            await self._refresh_tokens()

        return self._tokens.access_token

    @property
    def access_token(self) -> str:
        """
        Return the current access token (may be expired).

        Use ``get_valid_token()`` for auto-refresh behavior.
        """
        if self._tokens is None:
            self._load_tokens()
        assert self._tokens is not None
        return self._tokens.access_token

    # ── Token persistence ───────────────────────────────────

    def _load_tokens(self) -> None:
        """
        Load tokens from the JSON file.

        Raises
        ------
        RuntimeError
            If the token file is missing or malformed. The user must
            complete the initial OAuth flow to create it.
        """
        if not self._token_file.exists():
            raise RuntimeError(
                f"Token file '{self._token_file}' not found. "
                "Complete the cTrader OAuth authorization code flow first "
                "and save the tokens to this file. Expected format:\n"
                '{"access_token": "...", "refresh_token": "...", "expires_at": 1234567890}'
            )

        try:
            with open(self._token_file, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as exc:
            raise RuntimeError(
                f"Failed to read token file '{self._token_file}': {exc}"
            ) from exc

        access_token = data.get("access_token", "")
        refresh_token = data.get("refresh_token", "")

        if not access_token or not refresh_token:
            raise RuntimeError(
                f"Token file '{self._token_file}' is missing "
                "'access_token' or 'refresh_token'"
            )

        self._tokens = TokenData(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=float(data.get("expires_at", 0)),
        )

        logger.info(
            "Loaded tokens from %s (expires_at=%.0f, expired=%s)",
            self._token_file,
            self._tokens.expires_at,
            self._tokens.is_expired,
        )

    def _save_tokens(self) -> None:
        """
        Persist current tokens to the JSON file.

        Overwrites the file atomically to prevent corruption on crash.
        """
        if self._tokens is None:
            return

        data = {
            "access_token": self._tokens.access_token,
            "refresh_token": self._tokens.refresh_token,
            "expires_at": self._tokens.expires_at,
        }

        # Write to a temp file first, then rename for atomicity.
        tmp_path = self._token_file.with_suffix(".tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4)
            tmp_path.replace(self._token_file)
            logger.info("Saved refreshed tokens to %s", self._token_file)
        except OSError as exc:
            logger.error("Failed to save tokens: %s", exc)

    # ── Token refresh ───────────────────────────────────────

    async def _refresh_tokens(self) -> None:
        """
        Refresh the access token using the refresh token.

        Updates the in-memory token data and persists to disk.

        Raises
        ------
        RuntimeError
            If the refresh request fails.
        """
        if self._tokens is None:
            raise RuntimeError("Cannot refresh — no tokens loaded")

        params = {
            "grant_type": "refresh_token",
            "refresh_token": self._tokens.refresh_token,
            "client_id": self._client_id,
            "client_secret": self._client_secret,
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    _TOKEN_URL, params=params, timeout=aiohttp.ClientTimeout(total=15)
                ) as resp:
                    if resp.status != 200:
                        body = await resp.text()
                        raise RuntimeError(
                            f"Token refresh failed (HTTP {resp.status}): {body[:300]}"
                        )

                    data = await resp.json()
        except aiohttp.ClientError as exc:
            raise RuntimeError(f"Token refresh network error: {exc}") from exc

        new_access = data.get("accessToken", "")
        new_refresh = data.get("refreshToken", "")
        expires_in = int(data.get("expiresIn", 0))

        if not new_access or not new_refresh:
            raise RuntimeError(
                f"Token refresh returned incomplete data: {data}"
            )

        self._tokens = TokenData(
            access_token=new_access,
            refresh_token=new_refresh,
            expires_at=time.time() + expires_in,
        )

        self._save_tokens()

        logger.info(
            "Token refreshed successfully (expires in %d seconds)",
            expires_in,
        )
