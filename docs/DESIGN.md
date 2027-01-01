# Design Document — Social Media Studio (`omnipost-engine`)

## 1. Problem Statement

Turning a single blog post into a multi-platform social campaign is easy to prototype and hard to run reliably in production. Three failures dominate real publishing systems:

1. **Unenforced platform rules** — copy slips out over character limits, with wrong tone, or with too many/few hashtags.
2. **Unapproved publishing** — draft or rejected copy accidentally gets scheduled and posted.
3. **Duplicate or lost publishes** — network timeouts, retries, or a worker crash mid-batch result in double posts or silently dropped slots.

`omnipost-engine` solves all three using strict code-enforced constraint profiles, an explicit review workflow gate, a single `SocialPublisher` adapter seam, and an idempotent, crash-resumable SQLite-backed scheduler.

## 2. Explicit Non-Goals

- **No image generation, analytics, or engagement tracking.**
- **No publishing to real X, LinkedIn, or Instagram accounts.** Those platforms are represented by local mock adapters (`mock_x`, `mock_linkedin`). Only free, bot-friendly targets that the operator owns (Telegram channel or Discord webhook) are real.
- **No multi-tenant auth / billing layer.** This capstone focuses on single-workspace publishing correctness and resilience.

## 3. Platform Constraint Profiles

Validation runs on **both** generated variants and manually created/edited variants. Any violation rejects the write with HTTP `422` and a structured error listing every broken rule by name (`rule`, `message`, `actual`, `limit`).

| Platform | Max Length | Hashtags (min–max) | Tone Rules |
| :--- | :--- | :--- | :--- |
| `x` | 280 chars | 1–2 | Concise & punchy; max 1 exclamation mark; no banned hype phrases (`buy now`, `guaranteed`, `click here`, `100% free`, `act fast`, `dm me`); no ALL-CAPS shouting words (3+ consecutive 4+ letter caps words) |
| `linkedin` | 1300 chars | 2–5 | Professional & thoughtful; minimum 60 chars; no banned slang/clickbait (`lol`, `omg`, `bruh`, `smash that`, `click here`, `buy now`, `guaranteed`); max 1 exclamation mark; no emoji spam (>4 emojis) |
| `telegram` | 4096 chars | 1–4 | Clear & informative channel update; minimum 25 chars; no banned spam phrases (`buy now`, `guaranteed`, `act fast`, `click here`, `dm me`); max 2 exclamation marks |
| `discord` | 2000 chars | 0–3 | Conversational & direct; minimum 20 chars; no `@everyone` or `@here` mass mentions; no banned spam phrases (`buy now`, `guaranteed`, `act fast`, `click here`) |

## 4. `SocialPublisher` Adapter Interface

```python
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

class SocialPublisher(Protocol):
    name: str
    is_mock: bool
    def publish(self, request: PublishRequest) -> PublishResult: ...
```

Implementations:
- `TelegramPublisher` (`telegram`) — real Telegram Bot API `sendMessage`.
- `DiscordPublisher` (`discord`) — real Discord webhook `POST` with `wait=true`.
- `MockXPublisher` (`mock_x`) — records the post in `mock_posts` and returns a preview URL.
- `MockLinkedInPublisher` (`mock_linkedin`) — records the post in `mock_posts` and returns a preview URL.

Adapter selection is strictly configuration-driven via `PLATFORM_ADAPTER_<PLATFORM>` environment variables (e.g., `PLATFORM_ADAPTER_TELEGRAM=mock_x`). Zero business logic changes on swap.

## 5. Data Model (SQLite, WAL mode)

- **`posts`** — single source of truth for ingested blog posts (`id`, `source_type` [`url`|`markdown`], `source_url`, `title`, `content`, `created_at`).
- **`variants`** — one or more platform variants derived strictly from a stored `post_id` (`id`, `post_id`, `platform`, `body`, `hashtags_json`, `rendered_text`, `status` [`draft`|`approved`|`rejected`|`published`], `generator_provider`, `review_note`, `created_at`, `updated_at`).
- **`scheduled_slots`** — durable job queue (`id`, `variant_id`, `platform`, `adapter_override`, `scheduled_for`, `idempotency_key` UNIQUE, `status` [`pending`|`in_progress`|`published`|`failed`], `attempt_count`, `max_attempts`, `lease_owner`, `lease_expires_at`, `last_error`, `external_id`, `live_url`, `published_at`, `created_at`, `updated_at`).
- **`idempotency_ledger`** — authoritative once-only publish guard (`idempotency_key` UNIQUE PK, `slot_id`, `variant_id`, `adapter`, `external_id`, `live_url`, `created_at`). Written immediately after a successful adapter publish so any retry after a crash/timeout detects prior completion and never calls the external platform a second time.
- **`publish_attempts`** — append-only visible audit history of every attempt (`id`, `slot_id`, `variant_id`, `idempotency_key`, `adapter`, `attempt_number`, `worker_id`, `outcome` [`success`|`deduplicated`|`failure`], `external_id`, `live_url`, `error_message`, `duration_ms`, `created_at`).
- **`mock_posts`** — local persistence for mock adapters (`id`, `idempotency_key` UNIQUE, `adapter`, `platform`, `variant_id`, `slot_id`, `rendered_text`, `preview_url`, `created_at`).

## 6. Idempotency & Crash-Recovery Protocol

1. Idempotency key is deterministic per variant and slot: `sha256(f"{variant_id}:{normalized_scheduled_for_iso}")` (or caller-supplied key).
2. Worker atomically claims due slots (`status='pending' AND scheduled_for <= now`, **or** expired leases `status='in_progress' AND lease_expires_at <= now`) inside a `BEGIN IMMEDIATE` transaction.
3. Before calling the adapter, worker checks `idempotency_ledger`:
   - **Hit:** marks slot `published` using stored `external_id`/`live_url`, updates variant to `published`, appends a `publish_attempts` row with `outcome='deduplicated'`, and skips the adapter call.
   - **Miss:** calls `adapter.publish(request)`.
4. Immediately after `adapter.publish` succeeds, worker inserts into `idempotency_ledger` (`INSERT OR IGNORE`). (Even if the worker is killed immediately after this write and before finalizing `scheduled_slots`, the next worker run finds the ledger entry and reconciles cleanly with zero duplicate posts.)
5. Finally, worker marks `scheduled_slots.status = 'published'`, marks `variants.status = 'published'`, and records `publish_attempts` with `outcome='success'`.

## 7. API Surface

- `GET /health` — health check + DB & adapter status.
- `GET /api/config` — active constraint profiles, generator provider, and platform -> adapter mappings.
- `POST /api/posts` — ingest a blog post (`url` or `markdown`).
- `GET /api/posts` / `GET /api/posts/{post_id}` — list/read stored posts and their variants.
- `POST /api/posts/{post_id}/generate` — generate variants from the stored post for specified or default platforms.
- `POST /api/variants` — manually submit a variant (validates constraint profile; blocks invalid variants with `422` naming the broken rules).
- `GET /api/variants` / `GET /api/variants/{variant_id}` — list/read variants (filterable by `post_id`, `platform`, `status`).
- `PATCH /api/variants/{variant_id}` — edit body/hashtags (re-runs constraint validation; resets `approved` to `draft`).
- `POST /api/variants/{variant_id}/approve` — mark variant `approved`.
- `POST /api/variants/{variant_id}/reject` — mark variant `rejected`.
- `POST /api/slots` — schedule an **approved** variant (returns `409 Conflict` for non-approved variants). Idempotent on `(variant_id, scheduled_for)`.
- `GET /api/slots` / `GET /api/slots/{slot_id}` — inspect calendar / job queue.
- `POST /api/slots/{slot_id}/publish-now` — trigger immediate idempotent publish attempt for a slot (for testing retries/deduplication).
- `POST /api/worker/run-once` — run one durable scheduler tick on demand.
- `GET /api/history` — visible publish attempt history.
- `GET /api/mock-posts` / `GET /mock-preview/{mock_id}` — list & HTML-preview mock-published posts.
