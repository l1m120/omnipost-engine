"""SocialPublisher adapter layer."""

from app.adapters.base import AdapterError, PublishRequest, PublishResult, SocialPublisher
from app.adapters.registry import build_adapter, list_supported_adapters

__all__ = [
    "AdapterError",
    "PublishRequest",
    "PublishResult",
    "SocialPublisher",
    "build_adapter",
    "list_supported_adapters",
]
