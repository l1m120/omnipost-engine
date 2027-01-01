from __future__ import annotations

import httpx

from app.adapters.base import AdapterError, SocialPublisher
from app.adapters.discord import DiscordPublisher
from app.adapters.mock import MockLinkedInPublisher, MockXPublisher
from app.adapters.telegram import TelegramPublisher
from app.config import Settings
from app.db import Database


SUPPORTED_ADAPTERS = ("telegram", "discord", "mock_x", "mock_linkedin")


def list_supported_adapters() -> list[str]:
    return list(SUPPORTED_ADAPTERS)


def build_adapter(
    adapter_name: str,
    settings: Settings,
    db: Database,
    *,
    transport: httpx.BaseTransport | None = None,
) -> SocialPublisher:
    """Instantiate a SocialPublisher purely from configuration."""
    key = adapter_name.strip().lower()
    if key == "telegram":
        return TelegramPublisher(
            bot_token=settings.telegram_bot_token,
            chat_id=settings.telegram_chat_id,
            transport=transport,
        )
    if key == "discord":
        return DiscordPublisher(
            webhook_url=settings.discord_webhook_url,
            transport=transport,
        )
    if key == "mock_x":
        return MockXPublisher(db=db, public_base_url=settings.public_base_url)
    if key == "mock_linkedin":
        return MockLinkedInPublisher(db=db, public_base_url=settings.public_base_url)
    raise AdapterError(
        f"Unknown adapter '{adapter_name}'. Supported adapters: {', '.join(SUPPORTED_ADAPTERS)}."
    )
