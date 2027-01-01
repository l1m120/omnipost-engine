# Build Log — AI Usage & Engineering Notes

## How This Project Was Built

This capstone implementation was scaffolded and implemented with AI assistance (Antigravity / Gemini) based directly on the requirements in `Social Media Studio Live Capstone.pdf`.

## Stack Choices & Environment Facts

- **Detected machine environment:** Windows with Python `3.15.2` and `pip 26.2.2`. Node.js and Docker were not installed on the machine.
- **Chosen stack (100% free, \$0, zero credit card):**
  - **API & UI:** Python + FastAPI + Uvicorn + static zero-build HTML/CSS/JS dashboard.
  - **Database & Durable Queue:** SQLite with `WAL` mode, `synchronous = FULL`, `busy_timeout = 5000`, `BEGIN IMMEDIATE` lease claiming, and a separate `idempotency_ledger` table with a unique `idempotency_key` primary key.
  - **Adapters:** `SocialPublisher` Protocol with real `TelegramPublisher` + `DiscordPublisher`, and local `MockXPublisher` + `MockLinkedInPublisher`.
  - **Default Generator:** Deterministic template generator reading strictly from stored posts (optional Gemini / Ollama providers behind `.env`).

## Where AI Helped

- Translated the capstone brief into a one-page design doc (`docs/DESIGN.md`) covering constraint profiles, `SocialPublisher` interface, SQLite schema, idempotency protocol, and API surface.
- Verified prebuilt binary wheels existed for Python `3.15` (`pydantic_core-2.50.5-cp315-cp315-win_amd64.whl`) before installing dependencies.
- Implemented all modules (`config.py`, `db.py`, `models.py`, `constraints.py`, `ingestion.py`, `generator.py`, `adapters/`, `scheduler.py`, `worker.py`, `main.py`, `scripts/seed.py`, and the static dashboard).
- Wrote and executed the `pytest` suite covering all 6 acceptance probes, including a real subprocess `os._exit(137)` crash-after-ledger recovery test and a concurrent multi-thread worker race test.
- Added SSRF guards for URL ingestion, inline hashtag smuggling detection, and Telegram bot token redaction on error messages.

## Minor Issues Caught & Fixed During Build

1. **Inline PowerShell quoting error:** A quick one-liner Python script used to capture Probe 2/3/5 JSON transcripts hit a `SyntaxError` due to escaped quotes inside PowerShell double quotes. Fixed by using string concatenation instead of nested quotes in f-strings.
2. **Starlette deprecation warning:** `fastapi.testclient.TestClient` emits a `StarletteDeprecationWarning` on Starlette 1.11.2 about `httpx` vs `httpx2`. All 8 tests pass; noted here transparently.

## Operator Checklist Before Portal Submission

1. **Repository name:** The capstone brief requests naming the public GitHub repo `flyrank-capstone-social-studio` (this workspace is currently `omnipost-engine`). Rename the repo or confirm with your mentor if the current name is acceptable.
2. **Real free target live check (Probe 4):** Add your own `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` (or `DISCORD_WEBHOOK_URL`) to `.env`, run the server, approve a variant, schedule it 2 minutes out, and append the live `https://t.me/...` (or Discord) link to `EVIDENCE.md`.
3. **Commit history & secrets:** Review `git status` and ensure `.env` and `data/*.db` stay ignored. Commit in clear phases so reviewers can inspect your history.
4. **Code ownership:** Read through `app/constraints.py`, `app/adapters/`, and `app/scheduler.py` so you can explain every design decision in your own words.
