from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


class AdapterError(RuntimeError):
    """Raised when a publisher adapter fails to deliver or is misconfigured."""


@dataclass(frozen=True)
class PublishRequest:
    idempotency_key: str
    variant_id: int
    post_id: int
    platform: str
    slot_id: int
    scheduled_for: str
    body: str
    hashtags: list[str]
    rendered_text: str
    source_url: str | None = None


@dataclass(frozen=True)
class PublishResult:
    adapter: str
    external_id: str
    live_url: str
    raw_response: dict[str, Any]
    deduplicated: bool = False


@runtime_checkable
class SocialPublisher(Protocol):
    """Single seam between the publishing engine and every target platform."""

    name: str
    is_mock: bool

    def publish(self, request: PublishRequest) -> PublishResult:
        """Publish a single approved variant idempotently."""
        ...
