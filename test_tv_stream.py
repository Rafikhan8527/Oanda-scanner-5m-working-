"""
Quick diagnostic: prove that tvkit delivers real-time du messages
for BITSTAMP:BTCUSD (crypto, 24/7).

Run: python test_tv_stream.py
"""

import asyncio
import sys
import time
from datetime import datetime, timezone

# Force UTF-8 output on Windows
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tvkit.api.chart.ohlcv import OHLCV, OHLCVBar, OHLCVResponse
from pydantic import ValidationError

SYMBOL = "BITSTAMP:BTCUSD"
INTERVAL = "5"
TIMEOUT = 90  # seconds


async def main():
    print(f"=== TradingView Stream Diagnostic ===")
    print(f"Symbol: {SYMBOL}")
    print(f"Interval: {INTERVAL}")
    print(f"Will run for {TIMEOUT}s\n")

    client = OHLCV(max_attempts=3, base_backoff=1.0, max_backoff=10.0)

    async with client:
        start = time.monotonic()
        msg_count = 0
        du_count = 0
        ts_count = 0

        print("Connecting to raw stream...\n")

        async for raw_data in client.get_ohlcv_raw(
            exchange_symbol=SYMBOL,
            interval=INTERVAL,
            bars_count=2,
        ):
            elapsed = time.monotonic() - start
            if elapsed > TIMEOUT:
                print(f"\n[TIMEOUT] {TIMEOUT}s reached. Stopping.")
                break

            if not isinstance(raw_data, dict):
                continue

            msg_type = raw_data.get("m", "?")
            msg_count += 1

            if msg_type == "timescale_update":
                ts_count += 1
                try:
                    resp = OHLCVResponse.model_validate(raw_data)
                    bars = resp.ohlcv_bars
                    print(f"[{elapsed:6.1f}s] [INIT] timescale_update: {len(bars)} bars")
                    for b in bars:
                        dt = datetime.fromtimestamp(b.timestamp, tz=timezone.utc)
                        print(
                            f"         {dt.strftime('%Y-%m-%d %H:%M:%S UTC')}  "
                            f"O={b.open:.2f} H={b.high:.2f} L={b.low:.2f} C={b.close:.2f}"
                        )
                except Exception as e:
                    print(f"[{elapsed:6.1f}s] [INIT] timescale_update (parse error: {e})")

            elif msg_type == "du":
                du_count += 1
                try:
                    resp = OHLCVResponse.model_validate(raw_data)
                    bars = resp.ohlcv_bars
                    for b in bars:
                        dt = datetime.fromtimestamp(b.timestamp, tz=timezone.utc)
                        age = (datetime.now(timezone.utc) - dt).total_seconds()
                        print(
                            f"[{elapsed:6.1f}s] [LIVE] du #{du_count}: "
                            f"{dt.strftime('%H:%M:%S UTC')}  "
                            f"O={b.open:.2f} C={b.close:.2f}  "
                            f"(age={age:.0f}s)"
                        )
                except Exception as e:
                    print(f"[{elapsed:6.1f}s] [LIVE] du #{du_count} (parse error: {e})")

            elif msg_type == "qsd":
                if msg_count <= 5:
                    print(f"[{elapsed:6.1f}s] [QUOTE] qsd (quote data)")

            elif msg_type == "quote_completed":
                print(f"[{elapsed:6.1f}s] [OK] quote_completed")

            elif msg_type in ("series_loading", "series_completed",
                              "study_loading", "study_completed"):
                print(f"[{elapsed:6.1f}s] [INFO] {msg_type}")

            elif msg_type == "series_error":
                print(f"[{elapsed:6.1f}s] [ERROR] series_error: {raw_data}")
                break

            else:
                if msg_count <= 10:
                    print(f"[{elapsed:6.1f}s] [UNKNOWN] {msg_type}")

        print(f"\n=== Summary ===")
        print(f"Total messages: {msg_count}")
        print(f"timescale_update: {ts_count}")
        print(f"du (real-time): {du_count}")
        print(f"Duration: {time.monotonic() - start:.1f}s")

        if du_count > 0:
            print(f"\n>> PASS: Received {du_count} real-time du messages!")
            print("   The stream IS delivering live data.")
        else:
            print(f"\n>> FAIL: No du messages received in {TIMEOUT}s!")
            print("   The stream is NOT delivering live bar updates.")


if __name__ == "__main__":
    asyncio.run(main())
