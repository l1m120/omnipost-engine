from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import time
import uuid
from datetime import timedelta
from typing import Any, Callable

import httpx

from app.adapters.base import PublishRequest
from app.adapters.registry import build_adapter
from app.config import Settings
from app.db import Database, normalize_iso_timestamp, utc_now, utc_now_iso

logger = logging.getLogger("omnipost.scheduler")


class NotFoundError(LookupError):
    """Raised when a requested entity does not exist."""


class ScheduleRefusedError(ValueError):
    """Raised when a variant cannot be scheduled (e.g., not approved)."""


def compute_idempotency_key(variant_id: int, scheduled_for_iso: str) -> str:
    raw = f"{variant_id}:{scheduled_for_iso}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _row_to_slot(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


class PublishingService:
    """Durable, idempotent scheduling and publishing engine."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        *,
        http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self._http_transport = http_transport

    def schedule_variant(
        self,
        variant_id: int,
        scheduled_for: str,
        explicit_idempotency_key: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Schedule an approved variant for a slot. Returns `(slot_dict, created)`."""
        try:
            normalized_time = normalize_iso_timestamp(scheduled_for)
        except ValueError as exc:
            raise ValueError(
                f"Invalid ISO-8601 timestamp '{scheduled_for}'."
            ) from exc

        idempotency_key = (
            explicit_idempotency_key.strip()
            if explicit_idempotency_key and explicit_idempotency_key.strip()
            else compute_idempotency_key(variant_id, normalized_time)
        )
        now = utc_now_iso()

        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT * FROM scheduled_slots WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing is not None:
                    conn.execute("COMMIT")
                    return _row_to_slot(existing), False

                variant = conn.execute(
                    "SELECT id, platform, status FROM variants WHERE id = ?",
                    (variant_id,),
                ).fetchone()
                if variant is None:
                    conn.execute("ROLLBACK")
                    raise NotFoundError(f"Variant {variant_id} not found.")

                if variant["status"] != "approved":
                    conn.execute("ROLLBACK")
                    raise ScheduleRefusedError(
                        f"Variant {variant_id} has status '{variant['status']}' and cannot be scheduled. "
                        "Only 'approved' variants can be scheduled."
                    )

                cursor = conn.execute(
                    """
                    INSERT INTO scheduled_slots (
                        variant_id, platform, scheduled_for, idempotency_key,
                        status, attempt_count, max_attempts, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 'pending', 0, ?, ?, ?)
                    """,
                    (
                        variant["id"],
                        variant["platform"],
                        normalized_time,
                        idempotency_key,
                        self.settings.worker_max_attempts,
                        now,
                        now,
                    ),
                )
                slot_id = int(cursor.lastrowid)
                row = conn.execute(
                    "SELECT * FROM scheduled_slots WHERE id = ?", (slot_id,)
                ).fetchone()
                conn.execute("COMMIT")
                return _row_to_slot(row), True
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def claim_due_slots(self, worker_id: str, limit: int = 10) -> list[int]:
        """Atomically claim due pending slots and expired in_progress leases."""
        now_dt = utc_now()
        now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        lease_until = (
            now_dt + timedelta(seconds=self.settings.worker_lease_seconds)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")

        claimed_ids: list[int] = []
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    """
                    SELECT id FROM scheduled_slots
                    WHERE (status = 'pending' AND scheduled_for <= ?)
                       OR (status = 'in_progress' AND lease_expires_at <= ?)
                    ORDER BY scheduled_for ASC, id ASC
                    LIMIT ?
                    """,
                    (now_iso, now_iso, limit),
                ).fetchall()

                for row in rows:
                    slot_id = int(row["id"])
                    conn.execute(
                        """
                        UPDATE scheduled_slots
                        SET status = 'in_progress',
                            attempt_count = attempt_count + 1,
                            lease_owner = ?,
                            lease_expires_at = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (worker_id, lease_until, now_iso, slot_id),
                    )
                    claimed_ids.append(slot_id)

                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

        return claimed_ids

    def _record_attempt(
        self,
        conn: sqlite3.Connection,
        *,
        slot_id: int,
        variant_id: int,
        idempotency_key: str,
        adapter: str,
        attempt_number: int,
        worker_id: str,
        outcome: str,
        external_id: str | None = None,
        live_url: str | None = None,
        error_message: str | None = None,
        duration_ms: int = 0,
    ) -> None:
        conn.execute(
            """
            INSERT INTO publish_attempts (
                slot_id, variant_id, idempotency_key, adapter, attempt_number,
                worker_id, outcome, external_id, live_url, error_message,
                duration_ms, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                slot_id,
                variant_id,
                idempotency_key,
                adapter,
                attempt_number,
                worker_id,
                outcome,
                external_id,
                live_url,
                error_message,
                duration_ms,
                utc_now_iso(),
            ),
        )

    def _finalize_published(
        self,
        conn: sqlite3.Connection,
        *,
        slot_id: int,
        variant_id: int,
        adapter_name: str,
        external_id: str,
        live_url: str,
    ) -> None:
        now = utc_now_iso()
        conn.execute(
            """
            UPDATE scheduled_slots
            SET status = 'published',
                lease_owner = NULL,
                lease_expires_at = NULL,
                last_error = NULL,
                adapter_used = ?,
                external_id = ?,
                live_url = ?,
                published_at = COALESCE(published_at, ?),
                updated_at = ?
            WHERE id = ?
            """,
            (adapter_name, external_id, live_url, now, now, slot_id),
        )
        conn.execute(
            """
            UPDATE variants
            SET status = 'published', updated_at = ?
            WHERE id = ?
            """,
            (now, variant_id),
        )

    def process_slot(
        self,
        slot_id: int,
        worker_id: str,
        *,
        after_ledger_hook: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Publish a single claimed slot idempotently.

        Checks `idempotency_ledger` before calling the adapter and commits the ledger
        entry immediately after the adapter succeeds so a crash mid-publish never
        produces a duplicate post on restart.
        """
        started = time.monotonic()
        with self.db.connection() as conn:
            slot = conn.execute(
                """
                SELECT s.*, v.post_id, v.body, v.hashtags_json, v.rendered_text,
                       v.status AS variant_status, p.source_url
                FROM scheduled_slots s
                JOIN variants v ON v.id = s.variant_id
                JOIN posts p ON p.id = v.post_id
                WHERE s.id = ?
                """,
                (slot_id,),
            ).fetchone()
            if slot is None:
                raise NotFoundError(f"Slot {slot_id} not found.")

            slot_dict = dict(slot)
            idempotency_key = slot_dict["idempotency_key"]
            attempt_number = max(1, int(slot_dict["attempt_count"]))
            adapter_name = self.settings.adapter_for_platform(slot_dict["platform"])

            # 1. Check authoritative idempotency ledger BEFORE calling any adapter.
            ledger_hit = conn.execute(
                "SELECT * FROM idempotency_ledger WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if ledger_hit is not None:
                duration_ms = int((time.monotonic() - started) * 1000)
                conn.execute("BEGIN IMMEDIATE")
                self._finalize_published(
                    conn,
                    slot_id=slot_id,
                    variant_id=slot_dict["variant_id"],
                    adapter_name=ledger_hit["adapter"],
                    external_id=ledger_hit["external_id"],
                    live_url=ledger_hit["live_url"],
                )
                self._record_attempt(
                    conn,
                    slot_id=slot_id,
                    variant_id=slot_dict["variant_id"],
                    idempotency_key=idempotency_key,
                    adapter=ledger_hit["adapter"],
                    attempt_number=attempt_number,
                    worker_id=worker_id,
                    outcome="deduplicated",
                    external_id=ledger_hit["external_id"],
                    live_url=ledger_hit["live_url"],
                    error_message="Skipped duplicate publish: idempotency_key already recorded.",
                    duration_ms=duration_ms,
                )
                conn.execute("COMMIT")
                updated = conn.execute(
                    "SELECT * FROM scheduled_slots WHERE id = ?", (slot_id,)
                ).fetchone()
                return {
                    "slot": _row_to_slot(updated),
                    "outcome": "deduplicated",
                    "adapter": ledger_hit["adapter"],
                }

            # 2. Enforce approval safety net right before outbound publish.
            if slot_dict["variant_status"] != "approved":
                duration_ms = int((time.monotonic() - started) * 1000)
                err_msg = (
                    f"Blocked publish: variant {slot_dict['variant_id']} is "
                    f"'{slot_dict['variant_status']}', not 'approved'."
                )
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    UPDATE scheduled_slots
                    SET status = 'failed', lease_owner = NULL, lease_expires_at = NULL,
                        last_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (err_msg, utc_now_iso(), slot_id),
                )
                self._record_attempt(
                    conn,
                    slot_id=slot_id,
                    variant_id=slot_dict["variant_id"],
                    idempotency_key=idempotency_key,
                    adapter=adapter_name,
                    attempt_number=attempt_number,
                    worker_id=worker_id,
                    outcome="failure",
                    error_message=err_msg,
                    duration_ms=duration_ms,
                )
                conn.execute("COMMIT")
                updated = conn.execute(
                    "SELECT * FROM scheduled_slots WHERE id = ?", (slot_id,)
                ).fetchone()
                return {"slot": _row_to_slot(updated), "outcome": "failure", "adapter": adapter_name}

        # 3. Call the configured SocialPublisher adapter (zero platform-specific logic here).
        request = PublishRequest(
            idempotency_key=idempotency_key,
            variant_id=int(slot_dict["variant_id"]),
            post_id=int(slot_dict["post_id"]),
            platform=str(slot_dict["platform"]),
            slot_id=slot_id,
            scheduled_for=str(slot_dict["scheduled_for"]),
            body=str(slot_dict["body"]),
            hashtags=json.loads(slot_dict["hashtags_json"]),
            rendered_text=str(slot_dict["rendered_text"]),
            source_url=slot_dict.get("source_url"),
        )

        try:
            adapter = build_adapter(
                adapter_name,
                self.settings,
                self.db,
                transport=self._http_transport,
            )
            result = adapter.publish(request)
        except Exception as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            error_msg = str(exc)
            with self.db.connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                next_status = (
                    "pending"
                    if attempt_number < int(slot_dict["max_attempts"])
                    else "failed"
                )
                conn.execute(
                    """
                    UPDATE scheduled_slots
                    SET status = ?,
                        lease_owner = NULL,
                        lease_expires_at = NULL,
                        last_error = ?,
                        adapter_used = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (next_status, error_msg, adapter_name, utc_now_iso(), slot_id),
                )
                self._record_attempt(
                    conn,
                    slot_id=slot_id,
                    variant_id=slot_dict["variant_id"],
                    idempotency_key=idempotency_key,
                    adapter=adapter_name,
                    attempt_number=attempt_number,
                    worker_id=worker_id,
                    outcome="failure",
                    error_message=error_msg,
                    duration_ms=duration_ms,
                )
                conn.execute("COMMIT")
                updated = conn.execute(
                    "SELECT * FROM scheduled_slots WHERE id = ?", (slot_id,)
                ).fetchone()
            return {"slot": _row_to_slot(updated), "outcome": "failure", "adapter": adapter_name}

        # 4. Persist idempotency ledger entry immediately upon adapter success.
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT OR IGNORE INTO idempotency_ledger (
                    idempotency_key, slot_id, variant_id, adapter,
                    external_id, live_url, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    idempotency_key,
                    slot_id,
                    slot_dict["variant_id"],
                    result.adapter,
                    result.external_id,
                    result.live_url,
                    utc_now_iso(),
                ),
            )
            conn.execute("COMMIT")

        # Hook used by crash-recovery tests to simulate worker death after adapter publish
        # but BEFORE scheduled_slots/variants are finalized.
        if after_ledger_hook is not None:
            after_ledger_hook(slot_dict)

        # 5. Finalize slot + variant + publish history.
        duration_ms = int((time.monotonic() - started) * 1000)
        outcome = "deduplicated" if result.deduplicated else "success"
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._finalize_published(
                conn,
                slot_id=slot_id,
                variant_id=slot_dict["variant_id"],
                adapter_name=result.adapter,
                external_id=result.external_id,
                live_url=result.live_url,
            )
            self._record_attempt(
                conn,
                slot_id=slot_id,
                variant_id=slot_dict["variant_id"],
                idempotency_key=idempotency_key,
                adapter=result.adapter,
                attempt_number=attempt_number,
                worker_id=worker_id,
                outcome=outcome,
                external_id=result.external_id,
                live_url=result.live_url,
                error_message=(
                    "Adapter reported existing post for idempotency_key."
                    if result.deduplicated
                    else None
                ),
                duration_ms=duration_ms,
            )
            conn.execute("COMMIT")
            updated = conn.execute(
                "SELECT * FROM scheduled_slots WHERE id = ?", (slot_id,)
            ).fetchone()

        return {"slot": _row_to_slot(updated), "outcome": outcome, "adapter": result.adapter}

    def force_publish_slot(
        self,
        slot_id: int,
        worker_id: str | None = None,
    ) -> dict[str, Any]:
        """Claim and attempt publishing a specific slot immediately (safe to repeat)."""
        wid = worker_id or f"manual-{uuid.uuid4().hex[:6]}"
        now_dt = utc_now()
        now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        lease_until = (
            now_dt + timedelta(seconds=self.settings.worker_lease_seconds)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")

        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT id, status FROM scheduled_slots WHERE id = ?", (slot_id,)
            ).fetchone()
            if existing is None:
                conn.execute("ROLLBACK")
                raise NotFoundError(f"Slot {slot_id} not found.")
            conn.execute(
                """
                UPDATE scheduled_slots
                SET attempt_count = attempt_count + 1,
                    lease_owner = ?,
                    lease_expires_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (wid, lease_until, now_iso, slot_id),
            )
            conn.execute("COMMIT")

        return self.process_slot(slot_id, wid)

    def run_once(
        self,
        worker_id: str | None = None,
        limit: int = 10,
        *,
        after_ledger_hook: Callable[[dict[str, Any]], None] | None = None,
    ) -> list[dict[str, Any]]:
        """Claim and process all currently due slots (including crashed expired leases)."""
        wid = worker_id or f"worker-{uuid.uuid4().hex[:6]}"
        claimed_ids = self.claim_due_slots(wid, limit=limit)
        results: list[dict[str, Any]] = []
        for slot_id in claimed_ids:
            results.append(
                self.process_slot(slot_id, wid, after_ledger_hook=after_ledger_hook)
            )
        return results


class SchedulerWorker:
    """Background polling loop for embedded durable scheduling."""

    def __init__(self, service: PublishingService, poll_interval_seconds: float = 2.0) -> None:
        self.service = service
        self.poll_interval_seconds = max(0.2, poll_interval_seconds)
        self.worker_id = f"embedded-{uuid.uuid4().hex[:6]}"
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="omnipost-scheduler", daemon=True
        )
        self._thread.start()
        logger.info("Started embedded scheduler worker %s", self.worker_id)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            logger.info("Stopped embedded scheduler worker %s", self.worker_id)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                results = self.service.run_once(worker_id=self.worker_id)
                for res in results:
                    logger.info(
                        "Worker %s processed slot %s -> %s (%s)",
                        self.worker_id,
                        res["slot"]["id"],
                        res["outcome"],
                        res["adapter"],
                    )
            except Exception:
                logger.exception("Scheduler worker %s tick failed", self.worker_id)
            self._stop_event.wait(self.poll_interval_seconds)
