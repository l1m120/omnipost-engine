# Evidence — Requirements & Acceptance Probes

All proofs below were generated directly from the codebase in this repository using:

```powershell
.venv\Scripts\python -m pytest -v
```

## Automated Test Suite Output

```text
============================= test session starts =============================
platform win32 -- Python 3.15.2, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\limzi\omnipost-engine\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\limzi\omnipost-engine
plugins: anyio-4.17.0
collecting ... collected 8 items

tests/test_studio.py::test_probe1_ingest_markdown_and_generate_valid_variants PASSED [ 12%]
tests/test_studio.py::test_ingest_url_and_ssrf_protection PASSED         [ 25%]
tests/test_studio.py::test_probe2_constraint_violations_blocked_naming_rules PASSED [ 37%]
tests/test_studio.py::test_probe3_review_workflow_and_refused_unapproved_schedule PASSED [ 50%]
tests/test_studio.py::test_probe4_real_telegram_and_discord_adapters PASSED [ 62%]
tests/test_studio.py::test_probe5_idempotent_retries_and_subprocess_crash_recovery PASSED [ 75%]
tests/test_studio.py::test_probe5_concurrent_workers_publish_once PASSED [ 87%]
tests/test_studio.py::test_probe6_adapter_swap_via_config_only PASSED    [100%]

======================== 8 passed, 1 warning in 4.55s =========================
```

## Requirements Checklist

| Requirement | Proof | Status |
| :--- | :--- | :--- |
| **Ingestion** (URL or Markdown stored as single source of truth) | `test_probe1_ingest_markdown_and_generate_valid_variants`, `test_ingest_url_and_ssrf_protection` | PASS |
| **Constraint profiles enforced by code** (length, tone, hashtags) | `test_probe2_constraint_violations_blocked_naming_rules` + Probe 2 transcript below | PASS |
| **Review workflow** (`draft`/`approved`/`rejected`/`published`, unapproved schedule returns 4xx) | `test_probe3_review_workflow_and_refused_unapproved_schedule` + Probe 3 transcript below | PASS |
| **Adapter layer** (`SocialPublisher` seam, real + 2 mock adapters, config-only swap) | `test_probe4_real_telegram_and_discord_adapters`, `test_probe6_adapter_swap_via_config_only` | PASS |
| **Idempotent publish** (same variant + slot posts once under retries) | `test_probe5_idempotent_retries_and_subprocess_crash_recovery`, `test_probe5_concurrent_workers_publish_once` + Probe 5 transcript below | PASS |
| **Durable scheduling** (worker crash mid-publish restarts with zero duplicates) | `test_probe5_idempotent_retries_and_subprocess_crash_recovery` (real subprocess exit code `137` + recovery worker) | PASS |
| **Publish history** (each attempt recorded & visible with outcome) | `GET /api/history` transcript below + dashboard UI | PASS |
| **Secrets clean** (`.env` gitignored, `.env.example` committed, token redacted from error messages) | `.gitignore`, `.env.example`, token redaction assertion in `test_probe4_real_telegram_and_discord_adapters` | PASS |
| **README + Seed + One-command run** | `README.md`, `scripts/seed.py`, live smoke test transcript below | PASS |

## Acceptance Probe Transcripts

### Probe 1 — Ingest & Generate Valid Variants
Verified in `test_probe1_ingest_markdown_and_generate_valid_variants`:
- Ingests Markdown into `posts` (`201 Created`).
- Generates 4 distinct variants (`telegram`, `x`, `linkedin`, `discord`) strictly from the stored post (`201 Created`).
- Re-validates each generated variant against `validate_variant(...)`.

### Probe 2 — Bad Variant Blocked Naming Every Broken Rule
Real response captured from `POST /api/variants`:

```text
PROBE2_STATUS: 422
PROBE2_BODY: {"error": "constraint_violation", "platform": "x", "message": "Variant violates 'x' constraint profile [max_length, hashtag_max_count, tone_banned_phrase, tone_excessive_exclamations]: Rendered text is 340 chars, exceeding x max_length of 280.; Found 3 hashtag(s), exceeding x hashtag_max_count of 2.; Contains banned tone/spam phrase 'buy now' disallowed on x.; Found 2 exclamation mark(s), exceeding x tone_excessive_exclamations limit of 1.", "broken_rules": ["max_length", "hashtag_max_count", "tone_banned_phrase", "tone_excessive_exclamations"], "violations": [{"rule": "max_length", "message": "Rendered text is 340 chars, exceeding x max_length of 280.", "actual": 340, "limit": 280}, {"rule": "hashtag_max_count", "message": "Found 3 hashtag(s), exceeding x hashtag_max_count of 2.", "actual": 3, "limit": 2}, {"rule": "tone_banned_phrase", "message": "Contains banned tone/spam phrase 'buy now' disallowed on x.", "actual": "buy now", "limit": "must not appear"}, {"rule": "tone_excessive_exclamations", "message": "Found 2 exclamation mark(s), exceeding x tone_excessive_exclamations limit of 1.", "actual": 2, "limit": 1}]}
```

Also blocked in `test_probe2_constraint_violations_blocked_naming_rules`: inline hashtag sneaking (`#One #Two #Three` in `body`), `tone_all_caps_shouting`, and Discord `tone_mass_mention` (`@everyone`).

### Probe 3 — Unapproved Variant Cannot Be Scheduled (4xx)
Real response captured from `POST /api/slots` against a `draft` variant:

```text
PROBE3_STATUS: 409
PROBE3_BODY: {"error": "schedule_refused", "message": "Variant 1 has status 'draft' and cannot be scheduled. Only 'approved' variants can be scheduled."}
```

### Probe 4 — Real Free Target Adapter (`TelegramPublisher` & `DiscordPublisher`)
Verified via mocked HTTP transport in `test_probe4_real_telegram_and_discord_adapters`:
- `TelegramPublisher` sends `POST /bot<token>/sendMessage` with `{"chat_id": "@my_test_channel", "text": ...}` and constructs `https://t.me/my_test_channel/42`.
- `DiscordPublisher` sends `POST <webhook>?wait=true` and constructs `https://discord.com/channels/333/222/777`.
- Token redaction verified: `SUPER_SECRET_TOKEN` does not appear in raised error messages.
- **Note for final submission:** Before submitting to the portal, add your real `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` (or `DISCORD_WEBHOOK_URL`) to your local `.env`, schedule an approved variant 2 minutes out, and append the real live message link (`https://t.me/...`) here.

### Probe 5 — Idempotent Retry & Mid-Publish Crash Recovery
1. Repeated `POST /api/slots/{id}/publish-now` transcript:

```text
PROBE5_FIRST: success mock_x mock_x-1
PROBE5_RETRY: deduplicated mock_x mock_x-1
MOCK_COUNT: 1
HISTORY_OUTCOMES: ['deduplicated', 'success']
```

2. Real subprocess crash recovery (`test_probe5_idempotent_retries_and_subprocess_crash_recovery`):
   - Subprocess `python -m app.worker --once --crash-after-ledger` exited with code `137` right after committing `idempotency_ledger` and before updating `scheduled_slots`.
   - Slot remained stuck in `in_progress` with `lease_owner='crash-worker-1'`.
   - After the 1s lease expired, `python -m app.worker --once --worker-id recovery-worker-2` reclaimed the slot, hit `idempotency_ledger`, skipped sending a duplicate post, reconciled the slot to `published`, and recorded `outcome='deduplicated'`.
   - Final count in `mock_posts`: **1**.

### Probe 6 — Config-Only Adapter Swap
Verified in `test_probe6_adapter_swap_via_config_only`:
- Setting `platform_adapters={"telegram": "mock_x", ...}` with blank `telegram_bot_token` and `telegram_chat_id` routes a `telegram` variant through `MockXPublisher`, inserts 1 record in `mock_posts` (`platform="telegram"`, `adapter="mock_x"`), and serves the preview at `/mock-preview/1` (`HTTP 200`).

## Live Seed & Server Smoke Test

```text
Seeded 2 post(s) and 6 variant(s) into C:\Users\limzi\AppData\Local\Temp\tmpi61jm2sd\smoke.db.
Tip: Variant #1 (or the approved 'x' variant) is ready to schedule (e.g. 2027-01-01T03:58:25Z).
HEALTH: 200 {'status': 'ok', 'database': 'C:\\Users\\limzi\\AppData\\Local\\Temp\\tmpi61jm2sd\\smoke.db', 'embedded_worker': True, 'adapters': {'telegram': 'mock_x', 'discord': 'discord', 'x': 'mock_x', 'linkedin': 'mock_linkedin'}, 'counts': {'posts': 2, 'variants': 6, 'slots': 0}}
DASHBOARD: 200 7909 bytes
POSTS: 2
VARIANTS: 6
```
