"""
get_accounts.py

Lists every cTrader account associated with your OAuth access token.

Flow:
    1. Load .env
    2. Load tokens.json
    3. Connect to WebSocket
    4. Application Authentication (2100)
    5. GetAccountListByAccessTokenReq
    6. Print all returned accounts

Run:

    python get_accounts.py
"""

import asyncio
import json
import logging

from config import load_config
from providers.ctrader_auth import CTraderAuth
from providers.ctrader_stream import CTraderStream

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

logger = logging.getLogger(__name__)


async def main():

    config = load_config()

    auth = CTraderAuth(
        client_id=config.ctrader.client_id,
        client_secret=config.ctrader.client_secret,
        token_file=config.ctrader.token_file,
    )

    access_token = await auth.get_valid_token()

    stream = CTraderStream(
        host=config.ctrader.host,
        port=config.ctrader.port,
        client_id=config.ctrader.client_id,
        client_secret=config.ctrader.client_secret,
        account_id=0,          # Not used yet
        access_token=access_token,
    )

    try:

        print("\nConnecting...\n")

        # Connect websocket only
        uri = f"wss://{config.ctrader.host}:{config.ctrader.port}"

        stream._ws = await __import__("websockets").connect(uri)

        stream._running = True

        stream._listen_task = asyncio.create_task(
            stream._listen_loop()
        )

        print("✓ Connected")

        # Application Authentication (2100)

        await stream._authenticate_app()

        print("✓ Application authenticated")

        #
        # ProtoOAGetAccountListByAccessTokenReq
        #

        GET_ACCOUNT_LIST = 2149

        response = await stream._send_request(
            GET_ACCOUNT_LIST,
            {
                "accessToken": access_token
            },
        )

        print("\n")
        print("=" * 70)
        print("RAW RESPONSE")
        print("=" * 70)
        print(json.dumps(response, indent=4))
        print("=" * 70)

        payload = response.get("payload", {})

        #
        # Different protocol versions may use different keys.
        #

        accounts = (
            payload.get("ctidTraderAccount")
            or payload.get("account")
            or payload.get("accounts")
            or []
        )

        print("\n")

        if not accounts:
            print("No accounts returned.")
            print("Inspect the RAW RESPONSE above.")
            return

        print("=" * 70)
        print(f"FOUND {len(accounts)} ACCOUNT(S)")
        print("=" * 70)

        for i, account in enumerate(accounts, start=1):

            print()

            print(f"Account #{i}")

            for key, value in account.items():
                print(f"{key:30}: {value}")

            print("-" * 70)

    finally:

        await stream.disconnect()


if __name__ == "__main__":
    asyncio.run(main())