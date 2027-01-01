from __future__ import annotations

import sqlite3

from app.adapters.base import PublishRequest, PublishResult
from app.db import Database, utc_now_iso


class _BaseMockPublisher:
    """Mock adapter that records posts locally in SQLite and exposes a preview URL."""

    name: str = "mock"
    is_mock: bool = True

    def __init__(self, db: Database, public_base_url: str) -> None:
        self.db = db
        self.public_base_url = public_base_url.rstrip("/")

    def publish(self, request: PublishRequest) -> PublishResult:
        now = utc_now_iso()
        with self.db.connection() as conn:
            existing = conn.execute(
                "SELECT id, preview_url FROM mock_posts WHERE idempotency_key = ?",
                (request.idempotency_key,),
            ).fetchone()
            if existing is not None:
                return PublishResult(
                    adapter=self.name,
                    external_id=f"{self.name}-{existing['id']}",
                    live_url=existing["preview_url"],
                    raw_response={"mock_post_id": existing["id"], "deduplicated": True},
                    deduplicated=True,
                )

            try:
                cursor = conn.execute(
                    """
                    INSERT INTO mock_posts (
                        idempotency_key, adapter, platform, variant_id, slot_id,
                        rendered_text, source_url, preview_url, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        request.idempotency_key,
                        self.name,
                        request.platform,
                        request.variant_id,
                        request.slot_id,
                        request.rendered_text,
                        request.source_url,
                        "pending",
                        now,
                    ),
                )
                mock_id = int(cursor.lastrowid)
                preview_url = f"{self.public_base_url}/mock-preview/{mock_id}"
                conn.execute(
                    "UPDATE mock_posts SET preview_url = ? WHERE id = ?",
                    (preview_url, mock_id),
                )
                return PublishResult(
                    adapter=self.name,
                    external_id=f"{self.name}-{mock_id}",
                    live_url=preview_url,
                    raw_response={"mock_post_id": mock_id, "adapter": self.name},
                    deduplicated=False,
                )
            except sqlite3.IntegrityError:
                row = conn.execute(
                    "SELECT id, preview_url FROM mock_posts WHERE idempotency_key = ?",
                    (request.idempotency_key,),
                ).fetchone()
                if row is None:
                    raise
                return PublishResult(
                    adapter=self.name,
                    external_id=f"{self.name}-{row['id']}",
                    live_url=row["preview_url"],
                    raw_response={"mock_post_id": row["id"], "deduplicated": True},
                    deduplicated=True,
                )


class MockXPublisher(_BaseMockPublisher):
    name = "mock_x"
    is_mock = True


class MockLinkedInPublisher(_BaseMockPublisher):
    name = "mock_linkedin"
    is_mock = True
