"""Lightweight async httpx Telegram Bot API sendMessage client with retries & token redaction."""

import asyncio
import logging
from typing import Any, Dict

import httpx

logger = logging.getLogger(__name__)

TELEGRAM_MAX_MESSAGE_LEN = 4096
TELEGRAM_MAX_RETRIES = 3


class TelegramSender:
    """Minimal outbound Telegram Bot API sender (zero polling, low memory, token-redacted errors)."""

    def __init__(self, bot_token: str, chat_id: int) -> None:
        self._bot_token = bot_token
        self._base_url = f"https://api.telegram.org/bot{bot_token}"
        self._chat_id = chat_id

    def _redact(self, msg: str) -> str:
        if self._bot_token and self._bot_token in msg:
            return msg.replace(self._bot_token, "<REDACTED_BOT_TOKEN>")
        return msg

    async def send_message(self, text: str) -> int:
        """Send a plain-text message to Telegram with 429 retry_after & transient retry handling."""
        safe_text = text[:TELEGRAM_MAX_MESSAGE_LEN] if len(text) > TELEGRAM_MAX_MESSAGE_LEN else text
        payload = {
            "chat_id": self._chat_id,
            "text": safe_text,
            "disable_web_page_preview": True,
        }

        last_err = "Unknown Telegram error"
        for attempt in range(1, TELEGRAM_MAX_RETRIES + 1):
            try:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post(f"{self._base_url}/sendMessage", json=payload)

                if resp.status_code == 429:
                    retry_after = 5.0
                    try:
                        body: Dict[str, Any] = resp.json()
                        retry_after = float(body.get("parameters", {}).get("retry_after", 5.0))
                    except Exception:
                        pass
                    wait_sec = min(60.0, max(1.0, retry_after))
                    logger.warning(
                        "Telegram rate limit (429) on attempt %d/%d; sleeping %.1fs...",
                        attempt,
                        TELEGRAM_MAX_RETRIES,
                        wait_sec,
                    )
                    if attempt < TELEGRAM_MAX_RETRIES:
                        await asyncio.sleep(wait_sec)
                        continue

                if resp.status_code >= 500 and attempt < TELEGRAM_MAX_RETRIES:
                    backoff = 2.0 * attempt
                    logger.warning(
                        "Telegram server error (%d) on attempt %d/%d; retrying in %.1fs...",
                        resp.status_code,
                        attempt,
                        TELEGRAM_MAX_RETRIES,
                        backoff,
                    )
                    await asyncio.sleep(backoff)
                    continue

                resp.raise_for_status()
                data = resp.json()
                if not data.get("ok"):
                    raise RuntimeError(f"Telegram API rejected request: {self._redact(str(data))}")
                return int(data["result"]["message_id"])

            except httpx.TransportError as exc:
                last_err = self._redact(f"{type(exc).__name__}: {exc}")
                if attempt < TELEGRAM_MAX_RETRIES:
                    backoff = 2.0 * attempt
                    logger.warning(
                        "Telegram network error on attempt %d/%d (%s); retrying in %.1fs...",
                        attempt,
                        TELEGRAM_MAX_RETRIES,
                        type(exc).__name__,
                        backoff,
                    )
                    await asyncio.sleep(backoff)
                    continue
            except httpx.HTTPStatusError as exc:
                body_preview = ""
                try:
                    body_preview = f" - {exc.response.text[:200]}"
                except Exception:
                    pass
                last_err = self._redact(f"HTTP {exc.response.status_code}{body_preview}")
                break
            except Exception as exc:
                last_err = self._redact(f"{type(exc).__name__}: {exc}")
                break

        raise RuntimeError(f"Telegram send_message failed: {last_err}")
