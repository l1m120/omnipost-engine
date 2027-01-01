"""Standalone durable scheduler worker process.

Run with:
    python -m app.worker
or single tick:
    python -m app.worker --once
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
import uuid

from app.config import Settings
from app.db import Database
from app.scheduler import PublishingService


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("omnipost.worker")


def main() -> int:
    parser = argparse.ArgumentParser(description="omnipost-engine durable publish worker")
    parser.add_argument("--once", action="store_true", help="Process due slots once and exit")
    parser.add_argument(
        "--worker-id",
        default=f"cli-{uuid.uuid4().hex[:6]}",
        help="Identifier recorded in leases and publish_attempts",
    )
    parser.add_argument(
        "--crash-after-ledger",
        action="store_true",
        help="Fault injection for Probe 5: exit immediately after recording idempotency_ledger",
    )
    args = parser.parse_args()

    settings = Settings.from_env()
    db = Database(settings.sqlite_path)
    db.init_db()
    service = PublishingService(db, settings)

    def crash_hook(slot: dict) -> None:
        logger.warning(
            "SIMULATED CRASH: exiting abruptly after idempotency_ledger write for slot %s!",
            slot["id"],
        )
        os._exit(137)

    hook = crash_hook if args.crash_after_ledger else None

    if args.once:
        results = service.run_once(worker_id=args.worker_id, after_ledger_hook=hook)
        logger.info("Worker %s processed %d slot(s).", args.worker_id, len(results))
        for res in results:
            logger.info(
                "slot=%s outcome=%s adapter=%s key=%s",
                res["slot"]["id"],
                res["outcome"],
                res["adapter"],
                res["slot"]["idempotency_key"],
            )
        return 0

    stopping = False

    def handle_stop(signum: int, frame: object) -> None:
        nonlocal stopping
        logger.info("Received signal %s; shutting down worker %s...", signum, args.worker_id)
        stopping = True

    signal.signal(signal.SIGINT, handle_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, handle_stop)

    logger.info(
        "Worker %s started (db=%s, poll=%.1fs, lease=%ds)",
        args.worker_id,
        settings.sqlite_path,
        settings.worker_poll_interval_seconds,
        settings.worker_lease_seconds,
    )
    while not stopping:
        results = service.run_once(worker_id=args.worker_id, after_ledger_hook=hook)
        for res in results:
            logger.info(
                "slot=%s outcome=%s adapter=%s key=%s",
                res["slot"]["id"],
                res["outcome"],
                res["adapter"],
                res["slot"]["idempotency_key"],
            )
        time.sleep(settings.worker_poll_interval_seconds)

    return 0


if __name__ == "__main__":
    sys.exit(main())
