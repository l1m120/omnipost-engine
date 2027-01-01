from __future__ import annotations

import httpx

from app.adapters.base import AdapterError, PublishRequest, PublishResult


class TelegramPublisher:
    """Real free target adapter using the Telegram Bot API (sendMessage)."""

    name = "telegram"
    is_mock = False

    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.bot_token = bot_token.strip()
        self.chat_id = chat_id.strip()
        self._transport = transport

    def _build_live_url(self, chat: dict, message_id: int) -> str:
        username = chat.get("username")
        if username:
            return f"https://t.me/{username}/{message_id}"
        chat_id = str(chat.get("id", self.chat_id))
        if chat_id.startswith("-100"):
            return f"https://t.me/c/{chat_id[4:]}/{message_id}"
        return f"https://api.telegram.org/message/{message_id}"

    def publish(self, request: PublishRequest) -> PublishResult:
        if not self.bot_token or self.bot_token.startswith("your_"):
            raise AdapterError(
                "TELEGRAM_BOT_TOKEN is not configured. Set a real bot token in .env "
                "or swap PLATFORM_ADAPTER_TELEGRAM=mock_x."
            )
        if not self.chat_id or "your_test_channel" in self.chat_id:
            raise AdapterError(
                "TELEGRAM_CHAT_ID is not configured. Set your channel @username or chat id in .env."
            )

        endpoint = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": request.rendered_text,
            "disable_web_page_preview": False,
        }

        try:
            with httpx.Client(timeout=15.0, transport=self._transport) as client:
                response = client.post(endpoint, json=payload)
                try:
                    data = response.json()
                except ValueError:
                    data = None
                if response.status_code >= 400:
                    desc = (
                        data.get("description")
                        if isinstance(data, dict) and data.get("description")
                        else f"HTTP {response.status_code}"
                    )
                    # Never include the bot token or request URL in error messages.
                    raise AdapterError(
                        f"Telegram API error (HTTP {response.status_code}): {desc}"
                    )
                if not isinstance(data, dict):
                    raise AdapterError("Telegram returned invalid JSON response.")
        except httpx.HTTPError as exc:
            # Never include the bot token in error messages.
            raise AdapterError(f"Telegram sendMessage HTTP error: {type(exc).__name__}") from exc

        if not data.get("ok"):
            desc = data.get("description", "unknown error")
            raise AdapterError(f"Telegram API rejected message: {desc}")

        result = data.get("result") or {}
        message_id = result.get("message_id")
        if message_id is None:
            raise AdapterError("Telegram response did not include message_id.")

        chat = result.get("chat") or {}
        live_url = self._build_live_url(chat, int(message_id))
        return PublishResult(
            adapter=self.name,
            external_id=str(message_id),
            live_url=live_url,
            raw_response={"ok": True, "message_id": message_id, "chat_id": chat.get("id")},
        )
