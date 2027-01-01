from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_iso_timestamp(value: str | datetime) -> str:
    """Normalize any ISO-8601 timestamp or datetime to UTC Z format."""
    if isinstance(value, datetime):
        dt = value
    else:
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_type TEXT NOT NULL CHECK (source_type IN ('url', 'markdown')),
    source_url TEXT,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS variants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL,
    platform TEXT NOT NULL,
    body TEXT NOT NULL,
    hashtags_json TEXT NOT NULL,
    rendered_text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'approved', 'rejected', 'published')),
    generator_provider TEXT NOT NULL DEFAULT 'manual',
    review_note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (post_id) REFERENCES posts (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_variants_post_id ON variants (post_id);
CREATE INDEX IF NOT EXISTS idx_variants_status ON variants (status);

CREATE TABLE IF NOT EXISTS scheduled_slots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    variant_id INTEGER NOT NULL,
    platform TEXT NOT NULL,
    scheduled_for TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'in_progress', 'published', 'failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    lease_owner TEXT,
    lease_expires_at TEXT,
    last_error TEXT,
    adapter_used TEXT,
    external_id TEXT,
    live_url TEXT,
    published_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (variant_id) REFERENCES variants (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_slots_due ON scheduled_slots (status, scheduled_for);
CREATE INDEX IF NOT EXISTS idx_slots_lease ON scheduled_slots (status, lease_expires_at);

CREATE TABLE IF NOT EXISTS idempotency_ledger (
    idempotency_key TEXT PRIMARY KEY,
    slot_id INTEGER NOT NULL,
    variant_id INTEGER NOT NULL,
    adapter TEXT NOT NULL,
    external_id TEXT NOT NULL,
    live_url TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (slot_id) REFERENCES scheduled_slots (id) ON DELETE CASCADE,
    FOREIGN KEY (variant_id) REFERENCES variants (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS publish_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slot_id INTEGER NOT NULL,
    variant_id INTEGER NOT NULL,
    idempotency_key TEXT NOT NULL,
    adapter TEXT NOT NULL,
    attempt_number INTEGER NOT NULL,
    worker_id TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('success', 'deduplicated', 'failure')),
    external_id TEXT,
    live_url TEXT,
    error_message TEXT,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (slot_id) REFERENCES scheduled_slots (id) ON DELETE CASCADE,
    FOREIGN KEY (variant_id) REFERENCES variants (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_attempts_slot_id ON publish_attempts (slot_id);
CREATE INDEX IF NOT EXISTS idx_attempts_key ON publish_attempts (idempotency_key);

CREATE TABLE IF NOT EXISTS mock_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    adapter TEXT NOT NULL,
    platform TEXT NOT NULL,
    variant_id INTEGER NOT NULL,
    slot_id INTEGER NOT NULL,
    rendered_text TEXT NOT NULL,
    source_url TEXT,
    preview_url TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class Database:
    """Thin SQLite wrapper configured for concurrent worker durability."""

    def __init__(self, sqlite_path: str) -> None:
        self.sqlite_path = sqlite_path

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.sqlite_path,
            timeout=10.0,
            isolation_level=None,  # explicit transaction control
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        if self.sqlite_path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = FULL;")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    def init_db(self) -> None:
        with self.connection() as conn:
            conn.executescript(SCHEMA_SQL)
