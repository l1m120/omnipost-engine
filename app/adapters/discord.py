from __future__ import annotations

import httpx

from app.adapters.base import AdapterError, PublishRequest, PublishResult


class DiscordPublisher:
    """Real free target adapter using a Discord channel webhook."""

    name = "discord"
    is_mock = False

    def __init__(
        self,
        webhook_url: str,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.webhook_url = webhook_url.strip()
        self._transport = transport

    def publish(self, request: PublishRequest) -> PublishResult:
        if not self.webhook_url or "placeholder_token" in self.webhook_url:
            raise AdapterError(
                "DISCORD_WEBHOOK_URL is not configured. Set your webhook URL in .env "
                "or swap PLATFORM_ADAPTER_DISCORD=mock_x."
            )

        payload = {
            "content": request.rendered_text,
            "allowed_mentions": {"parse": []},
        }

        try:
            with httpx.Client(timeout=15.0, transport=self._transport) as client:
                response = client.post(
                    self.webhook_url,
                    params={"wait": "true"},
                    json=payload,
                )
                response.raise_for_status()
                data = response.json() if response.text.strip() else {}
        except httpx.HTTPError as exc:
            raise AdapterError(f"Discord webhook HTTP error: {type(exc).__name__}") from exc
        except ValueError as exc:
            raise AdapterError("Discord returned invalid JSON response.") from exc

        message_id = str(data.get("id") or request.idempotency_key[:16])
        channel_id = data.get("channel_id")
        guild_id = data.get("guild_id")
        if guild_id and channel_id and data.get("id"):
            live_url = f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"
        elif channel_id and data.get("id"):
            live_url = f"https://discord.com/channels/@me/{channel_id}/{message_id}"
        else:
            live_url = f"discord://webhook/{message_id}"

        return PublishResult(
            adapter=self.name,
            external_id=message_id,
            live_url=live_url,
            raw_response={"id": message_id, "channel_id": channel_id, "guild_id": guild_id},
        )
