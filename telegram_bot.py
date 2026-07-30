"""
Telegram bot command handler for remote monitoring.
"""

from __future__ import annotations

import asyncio
import logging
import time

import aiohttp

from config import AppConfig
from models import SignalDirection
from telegram import send_alert


logger = logging.getLogger(__name__)

# Store the last processed candle and signal for status responses.
_last_candle = None
_last_signal = None
_start_time = time.time()


def update_last_candle(candle) -> None:
    """Store the last processed candle for /last command."""
    global _last_candle
    _last_candle = candle


def update_last_signal(signal) -> None:
    """Store the last signal for /signal command."""
    global _last_signal
    _last_signal = signal


def get_uptime() -> str:
    """Return uptime in human-readable format."""
    uptime_seconds = int(time.time() - _start_time)
    hours = uptime_seconds // 3600
    minutes = (uptime_seconds % 3600) // 60
    return f"{hours}h {minutes}m"


class TelegramBot:
    """Handles incoming Telegram commands via long polling."""

    def __init__(self, config: AppConfig):
        self._config = config
        self._token = config.telegram.bot_token
        self._chat_id = config.telegram.chat_id
        self._offset = 0
        self._running = False
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        """Start the bot listener."""
        if not self._config.telegram.enabled:
            logger.info("Telegram disabled - bot commands not available")
            return
        self._running = True
        self._task = asyncio.create_task(self._poll_loop())
        logger.info("Telegram bot listener started")

    async def stop(self) -> None:
        """Stop the bot listener."""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _poll_loop(self) -> None:
        """Poll Telegram for new messages."""
        while self._running:
            try:
                await self._poll_updates()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Telegram polling error: {e}")
                await asyncio.sleep(5)

    async def _poll_updates(self) -> None:
        """Fetch and process updates from Telegram."""
        url = f"https://api.telegram.org/bot{self._token}/getUpdates"
        params = {
            "offset": self._offset + 1,
            "timeout": 30,
            "allowed_updates": ["message"],
        }

        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=params, timeout=aiohttp.ClientTimeout(total=35)) as resp:
                if resp.status != 200:
                    return
                data = await resp.json()
                if not data.get("ok"):
                    return

                for update in data.get("result", []):
                    self._offset = update.get("update_id", 0)
                    message = update.get("message")
                    if not message:
                        continue

                    chat_id = message.get("chat", {}).get("id")
                    if chat_id != self._config.telegram.chat_id:
                        continue

                    text = message.get("text", "")
                    if not text.startswith("/"):
                        continue

                    await self._handle_command(text, chat_id)

    async def _handle_command(self, command: str, chat_id: int) -> None:
        """Process a Telegram command and send a response."""
        response = None

        if command.lower() == "/alive":
            response = "✅ **Bot is alive and running!**\n\n" \
                       f"🕐 Uptime: {get_uptime()}"
        elif command.lower() == "/status":
            response = await self._get_status()
        elif command.lower() == "/last":
            response = await self._get_last_candle()
        elif command.lower() == "/signal":
            response = await self._get_last_signal()
        elif command.lower() == "/help":
            response = "📋 **Available commands:**\n\n" \
                       "/alive - Check if bot is running\n" \
                       "/status - Show current status\n" \
                       "/last - Show last closed candle\n" \
                       "/signal - Show last signal (if any)\n" \
                       "/help - Show this message"
        else:
            return

        if response:
            await asyncio.to_thread(send_alert, response, self._config)

    async def _get_status(self) -> str:
        """Generate status response."""
        global _last_candle

        status = f"📊 **Scanner Status**\n\n"
        status += f"🕐 Uptime: {get_uptime()}\n"
        status += f"📈 Symbol: {self._config.ticker}\n"
        status += f"⏱️ Interval: {self._config.interval}\n"

        if _last_candle:
            status += f"\n**Last Candle:**\n"
            status += f"🕐 {_last_candle.timestamp}\n"
            status += f"📊 O: {_last_candle.open}  H: {_last_candle.high}\n"
            status += f"📉 L: {_last_candle.low}  C: {_last_candle.close}"
        else:
            status += "\n⏳ Waiting for first candle..."

        return status

    async def _get_last_candle(self) -> str:
        """Return the last closed candle."""
        global _last_candle

        if not _last_candle:
            return "⏳ No candles processed yet."

        return f"🕯️ **Last Candle**\n\n" \
               f"📅 {_last_candle.timestamp}\n" \
               f"📊 O: {_last_candle.open}\n" \
               f"📈 H: {_last_candle.high}\n" \
               f"📉 L: {_last_candle.low}\n" \
               f"📊 C: {_last_candle.close}"

    async def _get_last_signal(self) -> str:
        """Return the last detected signal."""
        global _last_signal

        if not _last_signal:
            return "📡 No signals detected yet."

        direction = "BULLISH 🟢" if _last_signal.direction == SignalDirection.BULL else "BEARISH 🔴"
        return f"📡 **Last Signal**\n\n" \
               f"📅 {_last_signal.timestamp}\n" \
               f"📊 {direction}\n" \
               f"📈 {_last_signal.ticker}"