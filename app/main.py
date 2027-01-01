from __future__ import annotations

import html
import json
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.adapters.registry import list_supported_adapters
from app.config import Settings
from app.constraints import (
    ConstraintValidationError,
    serialize_profiles,
    validate_variant,
)
from app.db import Database, utc_now_iso
from app.generator import GenerationError, generate_variant_for_platform
from app.ingestion import IngestionError, extract_markdown_post, fetch_url_post
from app.models import (
    GenerateVariantsRequest,
    MockPostOut,
    PostCreate,
    PostDetailOut,
    PostOut,
    PublishAttemptOut,
    ReviewAction,
    SlotCreate,
    SlotOut,
    VariantCreate,
    VariantOut,
    VariantUpdate,
)
from app.scheduler import (
    NotFoundError,
    PublishingService,
    ScheduleRefusedError,
    SchedulerWorker,
)

STATIC_DIR = Path(__file__).parent / "static"


def _row_to_variant(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "post_id": row["post_id"],
        "platform": row["platform"],
        "body": row["body"],
        "hashtags": json.loads(row["hashtags_json"]),
        "rendered_text": row["rendered_text"],
        "status": row["status"],
        "generator_provider": row["generator_provider"],
        "review_note": row["review_note"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def create_app(
    settings: Settings | None = None,
    *,
    http_transport: httpx.BaseTransport | None = None,
    start_worker: bool | None = None,
) -> FastAPI:
    cfg = settings or Settings.from_env()
    db = Database(cfg.sqlite_path)
    db.init_db()
    publisher_service = PublishingService(db, cfg, http_transport=http_transport)
    should_run_worker = cfg.embedded_worker if start_worker is None else start_worker
    worker = SchedulerWorker(
        publisher_service, poll_interval_seconds=cfg.worker_poll_interval_seconds
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.init_db()
        if should_run_worker:
            worker.start()
        try:
            yield
        finally:
            if should_run_worker:
                worker.stop()

    app = FastAPI(
        title="omnipost-engine — Social Media Studio",
        description=(
            "Turns one blog post into constrained, reviewed, idempotently scheduled "
            "multi-platform social campaigns."
        ),
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.db = db
    app.state.publisher_service = publisher_service
    app.state.worker = worker

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # === Exception handlers ===
    @app.exception_handler(ConstraintValidationError)
    async def constraint_error_handler(
        request: Request, exc: ConstraintValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": "constraint_violation",
                "platform": exc.platform,
                "message": str(exc),
                "broken_rules": [v.rule for v in exc.violations],
                "violations": [v.model_dump() for v in exc.violations],
            },
        )

    @app.exception_handler(ScheduleRefusedError)
    async def schedule_refused_handler(
        request: Request, exc: ScheduleRefusedError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={
                "error": "schedule_refused",
                "message": str(exc),
            },
        )

    @app.exception_handler(IngestionError)
    async def ingestion_error_handler(
        request: Request, exc: IngestionError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={"error": "ingestion_failed", "message": str(exc)},
        )

    @app.exception_handler(NotFoundError)
    async def not_found_handler(request: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse(
            status_code=404,
            content={"error": "not_found", "message": str(exc)},
        )

    # === Dashboard & Meta ===
    @app.get("/", include_in_schema=False)
    def serve_dashboard():
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            return {"service": "omnipost-engine", "docs": "/docs"}
        return FileResponse(str(index_file))

    @app.get("/health")
    def health() -> dict[str, Any]:
        with db.connection() as conn:
            post_count = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
            variant_count = conn.execute("SELECT COUNT(*) FROM variants").fetchone()[0]
            slot_count = conn.execute("SELECT COUNT(*) FROM scheduled_slots").fetchone()[0]
        return {
            "status": "ok",
            "database": cfg.sqlite_path,
            "embedded_worker": should_run_worker,
            "adapters": cfg.platform_adapters,
            "counts": {
                "posts": post_count,
                "variants": variant_count,
                "slots": slot_count,
            },
        }

    @app.get("/api/config")
    def get_config() -> dict[str, Any]:
        return {
            "default_platforms": cfg.default_platforms,
            "platform_adapters": cfg.platform_adapters,
            "supported_adapters": list_supported_adapters(),
            "generator_provider": cfg.generator_provider,
            "worker_lease_seconds": cfg.worker_lease_seconds,
            "worker_max_attempts": cfg.worker_max_attempts,
            "embedded_worker": should_run_worker,
            "constraint_profiles": serialize_profiles(),
        }

    # === 1. Post Ingestion (single source of truth) ===
    @app.post("/api/posts", response_model=PostOut, status_code=201)
    def ingest_post(payload: PostCreate) -> dict[str, Any]:
        if payload.url and payload.url.strip():
            source_type = "url"
            source_url, title, content = fetch_url_post(
                payload.url,
                explicit_title=payload.title,
                transport=http_transport,
                skip_dns_check=http_transport is not None,
            )
        else:
            source_type = "markdown"
            source_url = None
            title, content = extract_markdown_post(
                payload.markdown or "", explicit_title=payload.title
            )

        now = utc_now_iso()
        with db.connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO posts (source_type, source_url, title, content, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (source_type, source_url, title, content, now),
            )
            post_id = int(cursor.lastrowid)
            row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
        return dict(row)

    @app.get("/api/posts", response_model=list[PostOut])
    def list_posts() -> list[dict[str, Any]]:
        with db.connection() as conn:
            rows = conn.execute("SELECT * FROM posts ORDER BY id DESC").fetchall()
        return [dict(row) for row in rows]

    @app.get("/api/posts/{post_id}", response_model=PostDetailOut)
    def get_post(post_id: int) -> dict[str, Any]:
        with db.connection() as conn:
            post = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
            if post is None:
                raise NotFoundError(f"Post {post_id} not found.")
            variants = conn.execute(
                "SELECT * FROM variants WHERE post_id = ? ORDER BY id ASC", (post_id,)
            ).fetchall()
        result = dict(post)
        result["variants"] = [_row_to_variant(v) for v in variants]
        return result

    # === 2. Variant Generation & Validation ===
    @app.post("/api/posts/{post_id}/generate", response_model=list[VariantOut], status_code=201)
    def generate_variants(
        post_id: int, payload: GenerateVariantsRequest | None = None
    ) -> list[dict[str, Any]]:
        req = payload or GenerateVariantsRequest()
        platforms = req.platforms or cfg.default_platforms

        with db.connection() as conn:
            post = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
            if post is None:
                raise NotFoundError(f"Post {post_id} not found.")
            post_dict = dict(post)

        generated: list[dict[str, Any]] = []
        for platform in platforms:
            try:
                generated.append(
                    generate_variant_for_platform(
                        post_dict,
                        platform,
                        cfg,
                        provider_override=req.provider,
                    )
                )
            except GenerationError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            except ValueError as exc:
                if isinstance(exc, ConstraintValidationError):
                    raise
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        now = utc_now_iso()
        saved: list[dict[str, Any]] = []
        with db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for item in generated:
                cursor = conn.execute(
                    """
                    INSERT INTO variants (
                        post_id, platform, body, hashtags_json, rendered_text,
                        status, generator_provider, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'draft', ?, ?, ?)
                    """,
                    (
                        post_id,
                        item["platform"],
                        item["body"],
                        json.dumps(item["hashtags"]),
                        item["rendered_text"],
                        item["generator_provider"],
                        now,
                        now,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM variants WHERE id = ?", (int(cursor.lastrowid),)
                ).fetchone()
                saved.append(_row_to_variant(row))
            conn.execute("COMMIT")
        return saved

    @app.post("/api/variants", response_model=VariantOut, status_code=201)
    def create_variant(payload: VariantCreate) -> dict[str, Any]:
        platform = payload.platform.strip().lower()
        # Enforce constraint profile BEFORE touching the database (Probe 2).
        try:
            rendered_text, normalized_tags = validate_variant(
                platform, payload.body, payload.hashtags
            )
        except ValueError as exc:
            if isinstance(exc, ConstraintValidationError):
                raise
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        now = utc_now_iso()
        with db.connection() as conn:
            post = conn.execute(
                "SELECT id FROM posts WHERE id = ?", (payload.post_id,)
            ).fetchone()
            if post is None:
                raise NotFoundError(f"Post {payload.post_id} not found.")
            cursor = conn.execute(
                """
                INSERT INTO variants (
                    post_id, platform, body, hashtags_json, rendered_text,
                    status, generator_provider, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'draft', 'manual', ?, ?)
                """,
                (
                    payload.post_id,
                    platform,
                    payload.body.strip(),
                    json.dumps(normalized_tags),
                    rendered_text,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM variants WHERE id = ?", (int(cursor.lastrowid),)
            ).fetchone()
        return _row_to_variant(row)

    @app.get("/api/variants", response_model=list[VariantOut])
    def list_variants(
        post_id: int | None = Query(default=None),
        platform: str | None = Query(default=None),
        status: str | None = Query(default=None),
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if post_id is not None:
            clauses.append("post_id = ?")
            params.append(post_id)
        if platform:
            clauses.append("platform = ?")
            params.append(platform.strip().lower())
        if status:
            clauses.append("status = ?")
            params.append(status.strip().lower())

        sql = "SELECT * FROM variants"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id DESC"

        with db.connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [_row_to_variant(r) for r in rows]

    @app.get("/api/variants/{variant_id}", response_model=VariantOut)
    def get_variant(variant_id: int) -> dict[str, Any]:
        with db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM variants WHERE id = ?", (variant_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"Variant {variant_id} not found.")
        return _row_to_variant(row)

    # === 3. Review Workflow ===
    @app.patch("/api/variants/{variant_id}", response_model=VariantOut)
    def edit_variant(variant_id: int, payload: VariantUpdate) -> dict[str, Any]:
        with db.connection() as conn:
            existing = conn.execute(
                "SELECT * FROM variants WHERE id = ?", (variant_id,)
            ).fetchone()
            if existing is None:
                raise NotFoundError(f"Variant {variant_id} not found.")
            if existing["status"] == "published":
                raise HTTPException(
                    status_code=409,
                    detail="Cannot edit a variant that has already been published.",
                )

            new_body = payload.body if payload.body is not None else existing["body"]
            new_tags = (
                payload.hashtags
                if payload.hashtags is not None
                else json.loads(existing["hashtags_json"])
            )
            rendered_text, normalized_tags = validate_variant(
                existing["platform"], new_body, new_tags
            )
            # Any content edit sends the variant back to 'draft' for re-approval.
            content_changed = (
                payload.body is not None or payload.hashtags is not None
            )
            next_status = "draft" if content_changed else existing["status"]
            note = (
                payload.review_note
                if payload.review_note is not None
                else existing["review_note"]
            )
            conn.execute(
                """
                UPDATE variants
                SET body = ?, hashtags_json = ?, rendered_text = ?,
                    status = ?, review_note = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_body.strip(),
                    json.dumps(normalized_tags),
                    rendered_text,
                    next_status,
                    note,
                    utc_now_iso(),
                    variant_id,
                ),
            )
            row = conn.execute(
                "SELECT * FROM variants WHERE id = ?", (variant_id,)
            ).fetchone()
        return _row_to_variant(row)

    @app.post("/api/variants/{variant_id}/approve", response_model=VariantOut)
    def approve_variant(
        variant_id: int, payload: ReviewAction | None = None
    ) -> dict[str, Any]:
        with db.connection() as conn:
            existing = conn.execute(
                "SELECT * FROM variants WHERE id = ?", (variant_id,)
            ).fetchone()
            if existing is None:
                raise NotFoundError(f"Variant {variant_id} not found.")
            if existing["status"] == "published":
                raise HTTPException(
                    status_code=409,
                    detail="Variant is already published.",
                )
            note = payload.note if payload and payload.note is not None else existing["review_note"]
            conn.execute(
                """
                UPDATE variants
                SET status = 'approved', review_note = ?, updated_at = ?
                WHERE id = ?
                """,
                (note, utc_now_iso(), variant_id),
            )
            row = conn.execute(
                "SELECT * FROM variants WHERE id = ?", (variant_id,)
            ).fetchone()
        return _row_to_variant(row)

    @app.post("/api/variants/{variant_id}/reject", response_model=VariantOut)
    def reject_variant(
        variant_id: int, payload: ReviewAction | None = None
    ) -> dict[str, Any]:
        with db.connection() as conn:
            existing = conn.execute(
                "SELECT * FROM variants WHERE id = ?", (variant_id,)
            ).fetchone()
            if existing is None:
                raise NotFoundError(f"Variant {variant_id} not found.")
            if existing["status"] == "published":
                raise HTTPException(
                    status_code=409,
                    detail="Cannot reject a variant that has already been published.",
                )
            note = payload.note if payload and payload.note is not None else existing["review_note"]
            conn.execute(
                """
                UPDATE variants
                SET status = 'rejected', review_note = ?, updated_at = ?
                WHERE id = ?
                """,
                (note, utc_now_iso(), variant_id),
            )
            row = conn.execute(
                "SELECT * FROM variants WHERE id = ?", (variant_id,)
            ).fetchone()
        return _row_to_variant(row)

    # === 4 & 5. Scheduling, Worker, History & Mock Previews ===
    @app.post("/api/slots", response_model=SlotOut)
    def create_slot(payload: SlotCreate) -> JSONResponse:
        try:
            slot, created = publisher_service.schedule_variant(
                variant_id=payload.variant_id,
                scheduled_for=payload.scheduled_for,
                explicit_idempotency_key=payload.idempotency_key,
            )
        except ValueError as exc:
            if isinstance(exc, ScheduleRefusedError):
                raise
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(status_code=201 if created else 200, content=slot)

    @app.get("/api/slots", response_model=list[SlotOut])
    def list_slots(status: str | None = Query(default=None)) -> list[dict[str, Any]]:
        with db.connection() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM scheduled_slots WHERE status = ? ORDER BY scheduled_for ASC, id ASC",
                    (status.strip().lower(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM scheduled_slots ORDER BY scheduled_for DESC, id DESC"
                ).fetchall()
        return [dict(r) for r in rows]

    @app.get("/api/slots/{slot_id}", response_model=SlotOut)
    def get_slot(slot_id: int) -> dict[str, Any]:
        with db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM scheduled_slots WHERE id = ?", (slot_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"Slot {slot_id} not found.")
        return dict(row)

    @app.post("/api/slots/{slot_id}/publish-now")
    def publish_slot_now(slot_id: int) -> dict[str, Any]:
        return publisher_service.force_publish_slot(slot_id)

    @app.post("/api/worker/run-once")
    def run_worker_once() -> dict[str, Any]:
        results = publisher_service.run_once(worker_id="api-manual")
        return {"processed": len(results), "results": results}

    @app.get("/api/history", response_model=list[PublishAttemptOut])
    def list_history(
        slot_id: int | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> list[dict[str, Any]]:
        with db.connection() as conn:
            if slot_id is not None:
                rows = conn.execute(
                    "SELECT * FROM publish_attempts WHERE slot_id = ? ORDER BY id DESC LIMIT ?",
                    (slot_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM publish_attempts ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    @app.get("/api/mock-posts", response_model=list[MockPostOut])
    def list_mock_posts() -> list[dict[str, Any]]:
        with db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM mock_posts ORDER BY id DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    @app.get("/mock-preview/{mock_id}", response_class=HTMLResponse, include_in_schema=False)
    def mock_preview(mock_id: int) -> HTMLResponse:
        with db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM mock_posts WHERE id = ?", (mock_id,)
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Mock post not found.")
        rendered = html.escape(row["rendered_text"])
        adapter = html.escape(row["adapter"])
        platform = html.escape(row["platform"])
        key = html.escape(row["idempotency_key"])
        created = html.escape(row["created_at"])
        source_link = (
            f'<p class="source">Source: '
            f'<a href="{html.escape(row["source_url"])}" target="_blank" rel="noopener">'
            f'{html.escape(row["source_url"])}</a></p>'
            if row["source_url"]
            else ""
        )
        page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Mock Preview · {adapter} #{mock_id}</title>
  <script>
    (function () {{
      try {{
        var saved = localStorage.getItem("theme");
        var theme = saved === "dark" || saved === "light"
          ? saved
          : (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
        document.documentElement.dataset.theme = theme;
      }} catch (e) {{}}
    }})();
  </script>
  <style>
    :root {{
      color-scheme: light;
      --bg: #f4f5f7;
      --surface: #fff;
      --border: #d9dee7;
      --divider: #e5e9f0;
      --text: #16181d;
      --muted: #5b6472;
      --badge-bg: #eef2ff;
      --badge-text: #3730a3;
      --link: #1d4ed8;
    }}
    [data-theme="dark"] {{
      color-scheme: dark;
      --bg: #0b0f17;
      --surface: #131926;
      --border: #263147;
      --divider: #202a3f;
      --text: #e6ebf5;
      --muted: #94a3b8;
      --badge-bg: rgba(99, 102, 241, 0.2);
      --badge-text: #a5b4fc;
      --link: #60a5fa;
    }}
    body {{ font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); margin: 0; padding: 40px 20px; }}
    .card {{ max-width: 600px; margin: 0 auto; background: var(--surface); border: 1px solid var(--border); border-radius: 14px; padding: 24px; box-shadow: 0 8px 24px rgba(15,23,42,.12); }}
    .meta {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; font-size: 13px; color: var(--muted); }}
    .badge {{ background: var(--badge-bg); color: var(--badge-text); padding: 4px 10px; border-radius: 999px; font-weight: 600; }}
    .body {{ white-space: pre-wrap; line-height: 1.55; font-size: 16px; }}
    .source {{ margin-top: 16px; font-size: 13px; color: var(--muted); }}
    .source a {{ color: var(--link); }}
    .foot {{ margin-top: 20px; padding-top: 12px; border-top: 1px solid var(--divider); font-size: 12px; color: var(--muted); font-family: ui-monospace, monospace; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="meta">
      <span class="badge">{adapter} ({platform}) · mock preview</span>
      <span>{created}</span>
    </div>
    <div class="body">{rendered}</div>
    {source_link}
    <div class="foot">idempotency_key: {key} · mock_post_id: {mock_id} · slot_id: {row["slot_id"]}</div>
  </div>
</body>
</html>"""
        return HTMLResponse(content=page)

    return app


app = create_app()
