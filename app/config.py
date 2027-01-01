from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_csv(value: str | None, default: list[str]) -> list[str]:
    if not value:
        return list(default)
    items = [item.strip().lower() for item in value.split(",") if item.strip()]
    return items or list(default)


def resolve_sqlite_path(database_url: str) -> str:
    """Extract a filesystem path from a sqlite:/// URL or raw path."""
    url = database_url.strip()
    if url.startswith("sqlite:///"):
        raw_path = url[len("sqlite:///") :]
    elif url.startswith("sqlite://"):
        raw_path = url[len("sqlite://") :]
    else:
        raw_path = url
    if raw_path == ":memory:":
        return ":memory:"
    path = Path(raw_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path.resolve())


@dataclass(frozen=True)
class Settings:
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    database_url: str = "sqlite:///./data/omnipost.db"
    embedded_worker: bool = True
    worker_poll_interval_seconds: float = 2.0
    worker_lease_seconds: int = 30
    worker_max_attempts: int = 3
    public_base_url: str = "http://127.0.0.1:8000"

    default_platforms: list[str] = field(
        default_factory=lambda: ["telegram", "x", "linkedin"]
    )
    platform_adapters: dict[str, str] = field(
        default_factory=lambda: {
            "telegram": "telegram",
            "discord": "discord",
            "x": "mock_x",
            "linkedin": "mock_linkedin",
        }
    )

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    discord_webhook_url: str = ""

    generator_provider: str = "template"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.2"

    @property
    def sqlite_path(self) -> str:
        return resolve_sqlite_path(self.database_url)

    def adapter_for_platform(self, platform: str) -> str:
        key = platform.strip().lower()
        return self.platform_adapters.get(key, key)

    @classmethod
    def from_env(cls) -> Settings:
        platform_adapters = {
            "telegram": os.getenv("PLATFORM_ADAPTER_TELEGRAM", "telegram").strip().lower(),
            "discord": os.getenv("PLATFORM_ADAPTER_DISCORD", "discord").strip().lower(),
            "x": os.getenv("PLATFORM_ADAPTER_X", "mock_x").strip().lower(),
            "linkedin": os.getenv("PLATFORM_ADAPTER_LINKEDIN", "mock_linkedin").strip().lower(),
        }
        return cls(
            app_host=os.getenv("APP_HOST", "127.0.0.1").strip(),
            app_port=int(os.getenv("APP_PORT", "8000")),
            database_url=os.getenv("DATABASE_URL", "sqlite:///./data/omnipost.db").strip(),
            embedded_worker=_parse_bool(os.getenv("EMBEDDED_WORKER"), default=True),
            worker_poll_interval_seconds=max(
                0.2, float(os.getenv("WORKER_POLL_INTERVAL_SECONDS", "2"))
            ),
            worker_lease_seconds=max(1, int(os.getenv("WORKER_LEASE_SECONDS", "30"))),
            worker_max_attempts=max(1, int(os.getenv("WORKER_MAX_ATTEMPTS", "3"))),
            public_base_url=os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8000")
            .strip()
            .rstrip("/"),
            default_platforms=_parse_csv(
                os.getenv("DEFAULT_PLATFORMS"), ["telegram", "x", "linkedin"]
            ),
            platform_adapters=platform_adapters,
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
            discord_webhook_url=os.getenv("DISCORD_WEBHOOK_URL", "").strip(),
            generator_provider=os.getenv("GENERATOR_PROVIDER", "template").strip().lower(),
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.0-flash").strip(),
            ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
            .strip()
            .rstrip("/"),
            ollama_model=os.getenv("OLLAMA_MODEL", "llama3.2").strip(),
        )
