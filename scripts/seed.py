"""Seed sample blog posts and multi-platform campaign variants.

Run with:
    python -m scripts.seed
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from app.config import Settings
from app.db import Database, utc_now_iso
from app.generator import generate_variant_for_platform


SAMPLE_POSTS = [
    {
        "title": "Why Idempotency Keys Matter in Background Publishing",
        "markdown": """# Why Idempotency Keys Matter in Background Publishing

Network timeouts are inevitable when calling external social APIs. When a worker sends a post and the response drops, a naive retry publishes the exact same update twice.

An idempotency key derived from the variant ID and scheduled slot solves this cleanly. Before sending, the worker checks a persistent ledger backed by a unique database constraint. If the key already succeeded, the retry skips the outbound call and records a deduplicated attempt.

Combined with short database leases, a worker that crashes mid-batch can restart safely and finish every remaining slot without creating duplicates.""",
    },
    {
        "title": "Designing Clean Adapter Seams for Multi-Platform APIs",
        "markdown": """# Designing Clean Adapter Seams for Multi-Platform APIs

Every social platform speaks a slightly different dialect. Telegram uses sendMessage with a bot token, Discord expects a webhook payload, and internal test environments need mock previews instead of live traffic.

Putting a single SocialPublisher interface between your scheduler and each platform keeps business logic clean. Swapping a live target for a local mock becomes a one-line configuration change rather than a risky refactor.

Strong constraint profiles complement the adapter seam by catching length, hashtag, and tone violations before copy ever reaches review.""",
    },
]


def seed() -> None:
    settings = Settings.from_env()
    db = Database(settings.sqlite_path)
    db.init_db()

    with db.connection() as conn:
        existing_count = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
        if existing_count > 0:
            print(
                f"Database already has {existing_count} post(s) at {settings.sqlite_path}. "
                "Skipping seed to stay idempotent."
            )
            return

    now = utc_now_iso()
    created_posts = 0
    created_variants = 0

    for sample in SAMPLE_POSTS:
        with db.connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO posts (source_type, source_url, title, content, created_at)
                VALUES ('markdown', NULL, ?, ?, ?)
                """,
                (sample["title"], sample["markdown"], now),
            )
            post_id = int(cur.lastrowid)
        created_posts += 1

        post_row = {"id": post_id, "title": sample["title"], "content": sample["markdown"], "source_url": None}
        for platform in settings.default_platforms:
            variant = generate_variant_for_platform(post_row, platform, settings)
            # Make the first post's X variant approved so users can immediately test scheduling.
            status = "approved" if (created_posts == 1 and platform == "x") else "draft"
            with db.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO variants (
                        post_id, platform, body, hashtags_json, rendered_text,
                        status, generator_provider, review_note, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        post_id,
                        variant["platform"],
                        variant["body"],
                        json.dumps(variant["hashtags"]),
                        variant["rendered_text"],
                        status,
                        variant["generator_provider"],
                        "Seeded approved example" if status == "approved" else None,
                        now,
                        now,
                    ),
                )
            created_variants += 1

    suggested_slot = (datetime.now(timezone.utc) + timedelta(minutes=2)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    print(f"Seeded {created_posts} post(s) and {created_variants} variant(s) into {settings.sqlite_path}.")
    print(f"Tip: Variant #1 (or the approved 'x' variant) is ready to schedule (e.g. {suggested_slot}).")


if __name__ == "__main__":
    seed()
