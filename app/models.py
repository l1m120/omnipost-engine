from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator


VariantStatus = Literal["draft", "approved", "rejected", "published"]
SlotStatus = Literal["pending", "in_progress", "published", "failed"]
AttemptOutcome = Literal["success", "deduplicated", "failure"]


class ConstraintViolation(BaseModel):
    rule: str
    message: str
    actual: str | int | None = None
    limit: str | int | None = None


class PostCreate(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    url: str | None = Field(default=None, max_length=2000)
    markdown: str | None = Field(default=None, max_length=200000)

    @model_validator(mode="after")
    def validate_source(self) -> PostCreate:
        has_url = bool(self.url and self.url.strip())
        has_markdown = bool(self.markdown and self.markdown.strip())
        if not has_url and not has_markdown:
            raise ValueError("Provide either 'url' or 'markdown' content to ingest a post.")
        if has_url and has_markdown:
            raise ValueError("Provide either 'url' or 'markdown', not both.")
        return self


class PostOut(BaseModel):
    id: int
    source_type: Literal["url", "markdown"]
    source_url: str | None
    title: str
    content: str
    created_at: str


class GenerateVariantsRequest(BaseModel):
    platforms: list[str] | None = None
    provider: str | None = None


class VariantCreate(BaseModel):
    post_id: int
    platform: str
    body: str
    hashtags: list[str] = Field(default_factory=list)


class VariantUpdate(BaseModel):
    body: str | None = None
    hashtags: list[str] | None = None
    review_note: str | None = None


class ReviewAction(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class VariantOut(BaseModel):
    id: int
    post_id: int
    platform: str
    body: str
    hashtags: list[str]
    rendered_text: str
    status: VariantStatus
    generator_provider: str
    review_note: str | None
    created_at: str
    updated_at: str


class SlotCreate(BaseModel):
    variant_id: int
    scheduled_for: str
    idempotency_key: str | None = Field(default=None, max_length=128)


class SlotOut(BaseModel):
    id: int
    variant_id: int
    platform: str
    scheduled_for: str
    idempotency_key: str
    status: SlotStatus
    attempt_count: int
    max_attempts: int
    lease_owner: str | None
    lease_expires_at: str | None
    last_error: str | None
    adapter_used: str | None
    external_id: str | None
    live_url: str | None
    published_at: str | None
    created_at: str
    updated_at: str


class PublishAttemptOut(BaseModel):
    id: int
    slot_id: int
    variant_id: int
    idempotency_key: str
    adapter: str
    attempt_number: int
    worker_id: str
    outcome: AttemptOutcome
    external_id: str | None
    live_url: str | None
    error_message: str | None
    duration_ms: int
    created_at: str


class MockPostOut(BaseModel):
    id: int
    idempotency_key: str
    adapter: str
    platform: str
    variant_id: int
    slot_id: int
    rendered_text: str
    source_url: str | None
    preview_url: str
    created_at: str


class PostDetailOut(PostOut):
    variants: list[VariantOut] = Field(default_factory=list)
