"""
cTrader OAuth Setup — One-time authorization code flow.

This script performs the initial OAuth Authorization Code flow
to obtain access and refresh tokens for the cTrader Open API.
Run this once to generate ``tokens.json``, then the bot handles
token refresh automatically via ``ctrader_auth.py``.

Usage:
    python oauth_setup.py

Flow:
    1. Reads CLIENT_ID and CLIENT_SECRET from ``.env``
    2. Opens the cTrader authorization page in your browser
    3. Starts a local HTTP server on port 8080
    4. Captures the authorization code from the callback
    5. Exchanges the code for access + refresh tokens
    6. Saves ``tokens.json`` in the project root

Requirements:
    - CTRADER_CLIENT_ID and CTRADER_CLIENT_SECRET set in ``.env``
    - Port 8080 available on localhost
    - A browser to complete the authorization
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
import webbrowser
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import aiohttp
from aiohttp import web
from dotenv import load_dotenv


# ═══════════════════════════════════════════════════════════
# ━━━ CONFIGURATION ━━━
# ═══════════════════════════════════════════════════════════

_REDIRECT_URI = "http://localhost:8080/callback"
_AUTH_URL = "https://connect.spotware.com/apps/auth"
_TOKEN_URL = "https://openapi.ctrader.com/apps/token"
_LISTEN_HOST = "0.0.0.0"
_LISTEN_PORT = 8080
_TOKEN_FILE = "tokens.json"

# Scopes: "trading" for full access, "accounts" for data-only.
_SCOPE = "trading"


# ═══════════════════════════════════════════════════════════
# ━━━ LOGGING ━━━
# ═══════════════════════════════════════════════════════════

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("oauth_setup")


# ═══════════════════════════════════════════════════════════
# ━━━ TOKEN EXCHANGE ━━━
# ═══════════════════════════════════════════════════════════


async def _exchange_code(
    code: str,
    client_id: str,
    client_secret: str,
) -> dict:
    """
    Exchange an authorization code for OAuth tokens.

    Parameters
    ----------
    code : str
        The authorization code from the callback.
    client_id : str
        cTrader application client ID.
    client_secret : str
        cTrader application client secret.

    Returns
    -------
    dict
        Token response containing accessToken, refreshToken, expiresIn.

    Raises
    ------
    RuntimeError
        If the token exchange fails.
    """
    params = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": _REDIRECT_URI,
        "client_id": client_id,
        "client_secret": client_secret,
    }

    logger.info("Exchanging authorization code for tokens...")

    async with aiohttp.ClientSession() as session:
        async with session.get(
            _TOKEN_URL,
            params=params,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            body = await resp.text()

            if resp.status != 200:
                raise RuntimeError(
                    f"Token exchange failed (HTTP {resp.status}): {body[:500]}"
                )

            try:
                data = await resp.json()
            except Exception:
                raise RuntimeError(
                    f"Token endpoint returned non-JSON response: {body[:500]}"
                )

    access_token = data.get("accessToken", "")
    refresh_token = data.get("refreshToken", "")
    expires_in = int(data.get("expiresIn", 0))

    if not access_token or not refresh_token:
        raise RuntimeError(f"Token response missing required fields: {data}")

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_in": expires_in,
    }


def _save_tokens(token_data: dict) -> Path:
    """
    Save tokens to ``tokens.json``.

    Parameters
    ----------
    token_data : dict
        Must contain ``access_token``, ``refresh_token``, ``expires_in``.

    Returns
    -------
    Path
        Absolute path to the saved token file.
    """
    token_file = Path(_TOKEN_FILE).resolve()
    payload = {
        "access_token": token_data["access_token"],
        "refresh_token": token_data["refresh_token"],
        "expires_at": time.time() + token_data["expires_in"],
    }

    with open(token_file, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=4)

    return token_file


# ═══════════════════════════════════════════════════════════
# ━━━ CALLBACK SERVER ━━━
# ═══════════════════════════════════════════════════════════


async def _run_oauth_flow(client_id: str, client_secret: str) -> None:
    """
    Run the complete OAuth flow: browser → callback → token exchange → save.

    Starts a temporary HTTP server on port 8080, opens the browser,
    waits for the callback, exchanges the code, saves tokens, and shuts down.
    """
    # Future that resolves when the callback is received.
    code_future: asyncio.Future[str] = asyncio.get_event_loop().create_future()

    # ── Callback handler ────────────────────────────────────

    async def _handle_callback(request: web.Request) -> web.Response:
        """Handle the OAuth redirect callback."""
        code = request.query.get("code", "")
        error = request.query.get("error", "")

        if error:
            msg = f"Authorization denied: {error}"
            logger.error(msg)
            if not code_future.done():
                code_future.set_exception(RuntimeError(msg))
            return web.Response(
                text=(
                    "<html><body style='font-family:sans-serif;text-align:center;padding:60px'>"
                    "<h1 style='color:#e74c3c'>&#10060; Authorization Failed</h1>"
                    f"<p>Error: {error}</p>"
                    "<p>You can close this tab.</p>"
                    "</body></html>"
                ),
                content_type="text/html",
            )

        if not code:
            msg = "No authorization code in callback"
            logger.error(msg)
            if not code_future.done():
                code_future.set_exception(RuntimeError(msg))
            return web.Response(
                text=(
                    "<html><body style='font-family:sans-serif;text-align:center;padding:60px'>"
                    "<h1 style='color:#e74c3c'>&#10060; Missing Code</h1>"
                    "<p>The callback did not contain an authorization code.</p>"
                    "<p>You can close this tab.</p>"
                    "</body></html>"
                ),
                content_type="text/html",
            )

        logger.info("Authorization code received")
        if not code_future.done():
            code_future.set_result(code)

        return web.Response(
            text=(
                "<html><body style='font-family:sans-serif;text-align:center;padding:60px'>"
                "<h1 style='color:#27ae60'>&#9989; Authorization Successful</h1>"
                "<p>Tokens are being saved. You can close this tab.</p>"
                "</body></html>"
            ),
            content_type="text/html",
        )

    # ── Start server ────────────────────────────────────────

    app = web.Application()
    app.router.add_get("/callback", _handle_callback)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, _LISTEN_HOST, _LISTEN_PORT)

    try:
        await site.start()
    except OSError as exc:
        logger.error(
            "Cannot start server on port %d: %s. "
            "Is another process using this port?",
            _LISTEN_PORT,
            exc,
        )
        await runner.cleanup()
        raise

    logger.info("Callback server listening on %s", _REDIRECT_URI)

    # ── Open browser ────────────────────────────────────────

    auth_url = (
        f"{_AUTH_URL}"
        f"?client_id={client_id}"
        f"&redirect_uri={_REDIRECT_URI}"
        f"&scope={_SCOPE}"
    )

    logger.info("Opening browser for authorization...")
    logger.info("If the browser does not open, visit this URL manually:")
    logger.info("  %s", auth_url)

    webbrowser.open(auth_url)

    # ── Wait for callback ───────────────────────────────────

    try:
        code = await asyncio.wait_for(code_future, timeout=300)
    except asyncio.TimeoutError:
        logger.error("Timed out waiting for authorization (5 minutes)")
        await runner.cleanup()
        raise RuntimeError("Authorization timed out")

    # ── Exchange code ───────────────────────────────────────

    try:
        token_data = await _exchange_code(code, client_id, client_secret)
    except Exception:
        await runner.cleanup()
        raise

    # ── Save tokens ─────────────────────────────────────────

    token_path = _save_tokens(token_data)
    expires_in = token_data["expires_in"]

    logger.info("=" * 50)
    logger.info("Tokens saved to: %s", token_path)
    logger.info("Access token expires in: %d days", expires_in // 86400)
    logger.info("=" * 50)

    # Brief delay so the browser response is delivered.
    await asyncio.sleep(1)
    await runner.cleanup()


# ═══════════════════════════════════════════════════════════
# ━━━ ENTRY POINT ━━━
# ═══════════════════════════════════════════════════════════


def main() -> None:
    """Entry point for the OAuth setup script."""
    logger.info("=" * 50)
    logger.info("cTrader OAuth Setup")
    logger.info("=" * 50)

    # Load .env from the script's directory.
    env_path = Path(__file__).parent / ".env"
    load_dotenv(dotenv_path=env_path)

    client_id = os.getenv("CTRADER_CLIENT_ID", "")
    client_secret = os.getenv("CTRADER_CLIENT_SECRET", "")

    if not client_id or not client_secret:
        logger.error(
            "CTRADER_CLIENT_ID and CTRADER_CLIENT_SECRET must be set in .env"
        )
        sys.exit(1)

    logger.info("Client ID: %s...%s", client_id[:4], client_id[-4:])
    logger.info("Redirect URI: %s", _REDIRECT_URI)
    logger.info("Token file: %s", Path(_TOKEN_FILE).resolve())

    # Check if tokens.json already exists.
    if Path(_TOKEN_FILE).exists():
        logger.warning(
            "tokens.json already exists — it will be overwritten"
        )

    try:
        asyncio.run(_run_oauth_flow(client_id, client_secret))
    except KeyboardInterrupt:
        logger.info("Cancelled by user")
        sys.exit(1)
    except RuntimeError as exc:
        logger.error("Setup failed: %s", exc)
        sys.exit(1)

    logger.info("Setup complete. You can now run: python main.py")


if __name__ == "__main__":
    main()
