# omnipost-engine — Social Media Studio

Turn one blog post (Markdown or URL) into a constrained, reviewed, and idempotently scheduled multi-platform social campaign. Built as a standalone, **\$0 / no-credit-card** backend capstone using **Python + FastAPI + SQLite (WAL)**.

## What It Does

1. **Single-Source Post Ingestion** — Accepts a blog post as pasted Markdown or a public URL (with SSRF guards and HTML-to-text extraction) and stores it in SQLite. All variant generation reads strictly from the stored post.
2. **Constraint-Enforced Variant Generation** — Generates distinct platform variants (`telegram`, `x`, `linkedin`, `discord`) using deterministic local templates by default (optional Gemini free tier or local Ollama via `.env`). Every variant — generated, manually submitted, or edited — is validated against its platform **constraint profile** (length, hashtag min/max/format, inline hashtag smuggling, banned hype phrases, exclamation limits, ALL-CAPS shouting, emoji limits, and Discord mass mentions). Violations are blocked with HTTP `422` naming every broken rule.
3. **Review Workflow** — Variants move through `draft` → `approved` | `rejected` → `published`. Only `approved` variants can be scheduled; trying to schedule a `draft`, `rejected`, or `published` variant returns HTTP `409 Conflict` with an explicit error message. Editing an approved variant resets it to `draft`.
4. **Adapter Seam (`SocialPublisher`)** — One protocol interface with four implementations:
   - `TelegramPublisher` (`telegram`) — real free target via Telegram Bot API `sendMessage`
   - `DiscordPublisher` (`discord`) — real free target via Discord webhook
   - `MockXPublisher` (`mock_x`) — records posts locally in `mock_posts` with HTML previews at `/mock-preview/{id}`
   - `MockLinkedInPublisher` (`mock_linkedin`) — records posts locally in `mock_posts` with HTML previews at `/mock-preview/{id}`
5. **Idempotent, Crash-Resumable Scheduling** — Every `(variant_id, scheduled_for)` gets a deterministic `idempotency_key` (`sha256`). A SQLite-backed durable queue with atomic `BEGIN IMMEDIATE` lease claiming and an `idempotency_ledger` table ensures a retry, timeout, concurrent worker race, or mid-publish crash publishes **exactly once**. Every attempt (including `deduplicated` skips) lands in the visible publish history.

## Architecture

```mermaid
flowchart TD
    A["Blog Post (URL or Markdown)"] --> B["Ingest & Store (SQLite: posts)"]
    B --> C["Variant Generator (template / Gemini / Ollama)"]
    C --> D["Constraint Profile Validator"]
    D -- "violation -> HTTP 422 (names broken rules)" --> X["Blocked Before Review"]
    D -- "valid" --> E["Review Workflow (draft -> approved | rejected)"]
    E -- "unapproved -> HTTP 409" --> Y["Schedule Refused"]
    E -- "approved" --> F["Durable Scheduler (scheduled_slots + leases)"]
    F --> G{"idempotency_ledger hit?"}
    G -- "yes" --> H["Skip outbound call -> record deduplicated attempt"]
    G -- "no" --> I["SocialPublisher Interface"]
    I --> J["TelegramPublisher (real)"]
    I --> K["DiscordPublisher (real)"]
    I --> L["MockXPublisher (local DB + preview)"]
    I --> M["MockLinkedInPublisher (local DB + preview)"]
    J & K & L & M --> N["Commit idempotency_ledger + mark published"]
    H & N --> O["Publish History (publish_attempts)"]
```

See [docs/DESIGN.md](docs/DESIGN.md) for the full one-page design document.

## Quickstart (One Command)

### 1. Set up environment (first time only)

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

> On macOS/Linux, use `.venv/bin/python` and `cp .env.example .env`.

### 2. Seed sample data

```powershell
.venv\Scripts\python -m scripts.seed
```

### 3. Run the server + embedded durable scheduler (one command)

```powershell
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- **Studio Dashboard:** `http://127.0.0.1:8000`
- **Interactive API Docs (Swagger):** `http://127.0.0.1:8000/docs`
- **Health Check:** `http://127.0.0.1:8000/health`

## Publishing to a Real Free Target

Set your own credentials in `.env` (never commit `.env` — it is in `.gitignore`):

- **Telegram (recommended):** Create a bot with `@BotFather`, add it as admin to your own channel, then set:
  ```env
  PLATFORM_ADAPTER_TELEGRAM=telegram
  TELEGRAM_BOT_TOKEN=123456789:your_real_token
  TELEGRAM_CHAT_ID=@your_channel_username
  ```
- **Discord webhook (alternative):** Server Settings → Integrations → Webhooks → New Webhook, then set:
  ```env
  PLATFORM_ADAPTER_DISCORD=discord
  DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...
  ```

## Swapping Adapters (Probe 6)

Zero business logic changes are required to swap an adapter. Edit `.env` (or pass the env var) and restart:

```env
# Route telegram variants to the local mock_x adapter instead of Telegram Bot API
PLATFORM_ADAPTER_TELEGRAM=mock_x
```

Verify active bindings via `GET /api/config` or the **Active Adapter Routing** panel on the dashboard.

## Running the Standalone Worker & Testing Crash Recovery (Probe 5)

To run the scheduler separately from the API, set `EMBEDDED_WORKER=false` in `.env` and start:

```powershell
.venv\Scripts\python -m app.worker
```

To run the automated test suite (including a real subprocess `os._exit(137)` crash-after-ledger recovery test):

```powershell
.venv\Scripts\python -m pytest -v
```

## API Surface

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/health` | Service health, DB path, active adapters, and counts |
| `GET` | `/api/config` | Active constraint profiles, adapter map, and generator config |
| `POST` | `/api/posts` | Ingest a blog post (`url` or `markdown`) |
| `GET` | `/api/posts` / `/api/posts/{id}` | List or inspect stored posts and variants |
| `POST` | `/api/posts/{id}/generate` | Generate & validate variants strictly from the stored post |
| `POST` | `/api/variants` | Manually submit a variant (returns `422` naming broken rules if invalid) |
| `GET` | `/api/variants` / `/api/variants/{id}` | List or inspect variants (filterable by `post_id`, `platform`, `status`) |
| `PATCH` | `/api/variants/{id}` | Edit copy/hashtags (re-validates; resets status to `draft`) |
| `POST` | `/api/variants/{id}/approve` | Approve a variant for scheduling |
| `POST` | `/api/variants/{id}/reject` | Reject a variant |
| `POST` | `/api/slots` | Schedule an **approved** variant (`409` if unapproved; idempotent on `(variant_id, scheduled_for)`) |
| `GET` | `/api/slots` / `/api/slots/{id}` | Inspect scheduled slots / durable queue |
| `POST` | `/api/slots/{id}/publish-now` | Trigger immediate idempotent publish attempt |
| `POST` | `/api/worker/run-once` | Run one durable worker tick manually |
| `GET` | `/api/history` | View full publish attempt history (`success`, `deduplicated`, `failure`) |
| `GET` | `/api/mock-posts` | List local mock-published records |
| `GET` | `/mock-preview/{mock_id}` | Render HTML preview of a mock-published post |

## Known Limitations

- **Single-node SQLite queue:** WAL mode with `BEGIN IMMEDIATE` and leases handles multiple local worker processes cleanly, but distributed multi-host deployments should move to PostgreSQL (`SELECT ... FOR UPDATE SKIP LOCKED`) or Redis + BullMQ.
- **Exactly-once boundary for external HTTP APIs:** If a worker is killed *during* the outbound TCP call before receiving the HTTP response from Telegram/Discord, an external API without native idempotency keys cannot distinguish an unreceived response from a dropped request. This system closes the post-response crash window completely via immediate `idempotency_ledger` persistence.
- **Template generator vs. LLM:** The default `template` provider is deterministic, free, and requires zero API keys. It extracts sentences and hashtags cleanly from the stored post rather than rewriting creatively; configure `GENERATOR_PROVIDER=gemini` or `ollama` in `.env` for LLM-generated copy.
- **URL extraction:** Uses stdlib `html.parser` with static HTML fetching — JavaScript-rendered SPAs will not execute client-side scripts.
