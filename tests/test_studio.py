from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.adapters.base import PublishRequest, SocialPublisher
from app.adapters.discord import DiscordPublisher
from app.adapters.telegram import TelegramPublisher
from app.config import Settings
from app.constraints import validate_variant
from app.db import Database
from app.ingestion import IngestionError, validate_fetch_url
from app.main import create_app
from app.scheduler import PublishingService


SAMPLE_MD = """# Building Crash-Safe Publishing Workers

Network timeouts happen even against reliable APIs. If a worker retries naively after a dropped response, your audience sees the same post twice.

Use a deterministic idempotency key derived from the variant and time slot. Check a persistent ledger backed by a unique constraint before calling any external API.

Pair idempotency keys with short database leases so a crashed worker restarts safely and completes pending work with zero duplicates.
"""


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    db_file = tmp_path / "test.db"
    defaults = dict(
        database_url=f"sqlite:///{db_file.as_posix()}",
        embedded_worker=False,
        worker_lease_seconds=1,
        worker_max_attempts=3,
        public_base_url="http://127.0.0.1:8000",
        default_platforms=["telegram", "x", "linkedin"],
        platform_adapters={
            "telegram": "mock_x",
            "discord": "mock_x",
            "x": "mock_x",
            "linkedin": "mock_linkedin",
        },
        telegram_bot_token="123456:TEST_SECRET_TOKEN",
        telegram_chat_id="@my_test_channel",
        discord_webhook_url="https://discord.com/api/webhooks/111/test-hook",
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _iso_offset(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def test_probe1_ingest_markdown_and_generate_valid_variants(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), start_worker=False)
    client = TestClient(app)

    post_resp = client.post("/api/posts", json={"markdown": SAMPLE_MD})
    assert post_resp.status_code == 201
    post = post_resp.json()
    assert post["source_type"] == "markdown"
    assert post["title"] == "Building Crash-Safe Publishing Workers"

    gen_resp = client.post(
        f"/api/posts/{post['id']}/generate",
        json={"platforms": ["telegram", "x", "linkedin", "discord"]},
    )
    assert gen_resp.status_code == 201
    variants = gen_resp.json()
    assert len(variants) == 4
    assert {v["platform"] for v in variants} == {"telegram", "x", "linkedin", "discord"}
    # Each generated variant must be distinct and pass its platform constraint profile.
    assert len({v["rendered_text"] for v in variants}) == 4
    for v in variants:
        assert v["status"] == "draft"
        validate_variant(v["platform"], v["body"], v["hashtags"])


def test_ingest_url_and_ssrf_protection(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        html = """
        <html>
          <head><title>Ignored Title</title><script>alert(1)</script></head>
          <body>
            <nav>Menu</nav>
            <article>
              <h1>Adapter Seams in Practice</h1>
              <p>A single SocialPublisher interface isolates platform API details cleanly.</p>
              <p>Mock adapters let engineers test scheduling without posting publicly.</p>
            </article>
            <footer>Footer noise</footer>
          </body>
        </html>
        """
        return httpx.Response(200, headers={"content-type": "text/html"}, text=html)

    transport = httpx.MockTransport(handler)
    app = create_app(_make_settings(tmp_path), http_transport=transport, start_worker=False)
    client = TestClient(app)

    resp = client.post("/api/posts", json={"url": "https://example.com/adapter-seams"})
    assert resp.status_code == 201
    data = resp.json()
    assert data["source_type"] == "url"
    assert data["title"] == "Adapter Seams in Practice"
    assert "SocialPublisher" in data["content"]
    assert "Menu" not in data["content"]
    assert "alert(1)" not in data["content"]

    with pytest.raises(IngestionError):
        validate_fetch_url("http://127.0.0.1:8000/internal")
    with pytest.raises(IngestionError):
        validate_fetch_url("file:///etc/passwd")


def test_probe2_constraint_violations_blocked_naming_rules(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), start_worker=False)
    client = TestClient(app)
    post_id = client.post("/api/posts", json={"markdown": SAMPLE_MD}).json()["id"]

    # Breaks max_length, hashtag_max_count, tone_banned_phrase, tone_excessive_exclamations, tone_all_caps_shouting
    bad_resp = client.post(
        "/api/variants",
        json={
            "post_id": post_id,
            "platform": "x",
            "body": "BUY NOW THIS CRAZY SUPER AWESOME DEAL!! " + ("word " * 60),
            "hashtags": ["#One", "#Two", "#Three"],
        },
    )
    assert bad_resp.status_code == 422
    err = bad_resp.json()
    assert err["error"] == "constraint_violation"
    broken = set(err["broken_rules"])
    assert "max_length" in broken
    assert "hashtag_max_count" in broken
    assert "tone_banned_phrase" in broken
    assert "tone_excessive_exclamations" in broken
    assert "tone_all_caps_shouting" in broken

    # Ensure inline hashtags cannot sneak past hashtag_max_count
    sneak_resp = client.post(
        "/api/variants",
        json={
            "post_id": post_id,
            "platform": "x",
            "body": "Testing inline tags #One #Two #Three in the message body.",
            "hashtags": [],
        },
    )
    assert sneak_resp.status_code == 422
    assert "hashtag_max_count" in sneak_resp.json()["broken_rules"]

    # Discord mass mention blocked
    discord_resp = client.post(
        "/api/variants",
        json={
            "post_id": post_id,
            "platform": "discord",
            "body": "Hey @everyone check out our brand new engineering post right now.",
            "hashtags": ["#Dev"],
        },
    )
    assert discord_resp.status_code == 422
    assert "tone_mass_mention" in discord_resp.json()["broken_rules"]

    # Zero bad variants persisted
    assert client.get("/api/variants").json() == []


def test_probe3_review_workflow_and_refused_unapproved_schedule(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), start_worker=False)
    client = TestClient(app)
    post_id = client.post("/api/posts", json={"markdown": SAMPLE_MD}).json()["id"]
    variant = client.post(
        f"/api/posts/{post_id}/generate", json={"platforms": ["x"]}
    ).json()[0]

    # Draft cannot be scheduled -> 409 Conflict
    r_draft = client.post(
        "/api/slots",
        json={"variant_id": variant["id"], "scheduled_for": _iso_offset(120)},
    )
    assert r_draft.status_code == 409
    assert "draft" in r_draft.json()["message"].lower()

    # Rejected cannot be scheduled -> 409 Conflict
    rej = client.post(
        f"/api/variants/{variant['id']}/reject", json={"note": "Too terse"}
    )
    assert rej.status_code == 200
    assert rej.json()["status"] == "rejected"
    r_rej = client.post(
        "/api/slots",
        json={"variant_id": variant["id"], "scheduled_for": _iso_offset(120)},
    )
    assert r_rej.status_code == 409
    assert "rejected" in r_rej.json()["message"].lower()

    # Approve -> scheduling succeeds
    app_resp = client.post(
        f"/api/variants/{variant['id']}/approve", json={"note": "Looks good"}
    )
    assert app_resp.status_code == 200
    assert app_resp.json()["status"] == "approved"

    # Editing an approved variant resets status back to 'draft'
    edit_resp = client.patch(
        f"/api/variants/{variant['id']}",
        json={"body": "Idempotency keys prevent duplicate social posts during retries."},
    )
    assert edit_resp.status_code == 200
    assert edit_resp.json()["status"] == "draft"

    # Must re-approve before scheduling
    assert (
        client.post(
            "/api/slots",
            json={"variant_id": variant["id"], "scheduled_for": _iso_offset(120)},
        ).status_code
        == 409
    )
    client.post(f"/api/variants/{variant['id']}/approve")
    ok_slot = client.post(
        "/api/slots",
        json={"variant_id": variant["id"], "scheduled_for": _iso_offset(120)},
    )
    assert ok_slot.status_code == 201
    assert ok_slot.json()["status"] == "pending"


def test_probe4_real_telegram_and_discord_adapters(tmp_path: Path) -> None:
    captured_tg: dict = {}

    def tg_handler(request: httpx.Request) -> httpx.Response:
        captured_tg["url"] = str(request.url)
        captured_tg["payload"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": {
                    "message_id": 42,
                    "chat": {"id": -1001234567890, "username": "my_test_channel"},
                },
            },
        )

    tg_settings = _make_settings(
        tmp_path,
        platform_adapters={"telegram": "telegram", "x": "mock_x", "linkedin": "mock_linkedin"},
    )
    app = create_app(
        tg_settings, http_transport=httpx.MockTransport(tg_handler), start_worker=False
    )
    client = TestClient(app)
    post_id = client.post("/api/posts", json={"markdown": SAMPLE_MD}).json()["id"]
    variant = client.post(
        f"/api/posts/{post_id}/generate", json={"platforms": ["telegram"]}
    ).json()[0]
    client.post(f"/api/variants/{variant['id']}/approve")
    slot = client.post(
        "/api/slots",
        json={"variant_id": variant["id"], "scheduled_for": _iso_offset(-5)},
    ).json()

    run = client.post("/api/worker/run-once").json()
    assert run["processed"] == 1
    assert run["results"][0]["outcome"] == "success"
    assert run["results"][0]["adapter"] == "telegram"
    assert run["results"][0]["slot"]["live_url"] == "https://t.me/my_test_channel/42"
    assert captured_tg["payload"]["chat_id"] == "@my_test_channel"
    assert captured_tg["payload"]["text"] == variant["rendered_text"]

    # Confirm Telegram error redacts bot token
    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="Server error")

    bad_tg = TelegramPublisher(
        "999:SUPER_SECRET_TOKEN",
        "@chan",
        transport=httpx.MockTransport(fail_handler),
    )
    assert isinstance(bad_tg, SocialPublisher)
    with pytest.raises(RuntimeError) as exc_info:
        bad_tg.publish(
            PublishRequest(
                idempotency_key="k1",
                variant_id=1,
                post_id=1,
                platform="telegram",
                slot_id=1,
                scheduled_for=_iso_offset(0),
                body="hello",
                hashtags=[],
                rendered_text="hello world",
            )
        )
    assert "SUPER_SECRET_TOKEN" not in str(exc_info.value)

    # Confirm Discord adapter sends webhook payload and builds live URL
    def discord_handler(request: httpx.Request) -> httpx.Response:
        assert "wait=true" in str(request.url)
        return httpx.Response(
            200,
            json={"id": "777", "channel_id": "222", "guild_id": "333"},
        )

    discord = DiscordPublisher(
        "https://discord.com/api/webhooks/111/abc",
        transport=httpx.MockTransport(discord_handler),
    )
    res = discord.publish(
        PublishRequest(
            idempotency_key="k2",
            variant_id=1,
            post_id=1,
            platform="discord",
            slot_id=1,
            scheduled_for=_iso_offset(0),
            body="hello",
            hashtags=[],
            rendered_text="hello discord",
        )
    )
    assert res.live_url == "https://discord.com/channels/333/222/777"


def test_probe5_idempotent_retries_and_subprocess_crash_recovery(tmp_path: Path) -> None:
    db_file = tmp_path / "crash.db"
    settings = _make_settings(tmp_path, database_url=f"sqlite:///{db_file.as_posix()}")
    app = create_app(settings, start_worker=False)
    client = TestClient(app)

    post_id = client.post("/api/posts", json={"markdown": SAMPLE_MD}).json()["id"]
    variant = client.post(
        f"/api/posts/{post_id}/generate", json={"platforms": ["x"]}
    ).json()[0]
    client.post(f"/api/variants/{variant['id']}/approve")

    slot_time = _iso_offset(-10)
    slot_a = client.post(
        "/api/slots", json={"variant_id": variant["id"], "scheduled_for": slot_time}
    )
    assert slot_a.status_code == 201
    # Duplicate schedule request returns existing slot (200) instead of creating a second one.
    slot_b = client.post(
        "/api/slots", json={"variant_id": variant["id"], "scheduled_for": slot_time}
    )
    assert slot_b.status_code == 200
    assert slot_a.json()["id"] == slot_b.json()["id"]
    slot_id = slot_a.json()["id"]

    # Subprocess worker 1: publishes via adapter, commits idempotency_ledger,
    # then dies abruptly (os._exit(137)) BEFORE finalizing scheduled_slots!
    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": settings.database_url,
            "PLATFORM_ADAPTER_X": "mock_x",
            "WORKER_LEASE_SECONDS": "1",
            "EMBEDDED_WORKER": "false",
        }
    )
    crashed = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.worker",
            "--once",
            "--worker-id",
            "crash-worker-1",
            "--crash-after-ledger",
        ],
        env=env,
        cwd=str(Path(__file__).resolve().parent.parent),
        capture_output=True,
        text=True,
    )
    assert crashed.returncode == 137

    # Slot is stuck in 'in_progress' right after the crash!
    stuck = client.get(f"/api/slots/{slot_id}").json()
    assert stuck["status"] == "in_progress"
    assert stuck["lease_owner"] == "crash-worker-1"

    # Wait briefly for lease expiry (simulate restarted worker recovering stale lease)
    import time
    time.sleep(1.2)

    recovered = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.worker",
            "--once",
            "--worker-id",
            "recovery-worker-2",
        ],
        env=env,
        cwd=str(Path(__file__).resolve().parent.parent),
        capture_output=True,
        text=True,
    )
    assert recovered.returncode == 0

    final_slot = client.get(f"/api/slots/{slot_id}").json()
    assert final_slot["status"] == "published"

    # Extra manual retries MUST stay deduplicated.
    retry_res = client.post(f"/api/slots/{slot_id}/publish-now").json()
    assert retry_res["outcome"] == "deduplicated"

    mocks = client.get("/api/mock-posts").json()
    assert len(mocks) == 1  # EXACTLY ONE POST, NEVER DUPLICATED!

    history = client.get(f"/api/history?slot_id={slot_id}").json()
    assert len(history) >= 2
    assert all(h["outcome"] == "deduplicated" for h in history)


def test_probe5_concurrent_workers_publish_once(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    db = Database(settings.sqlite_path)
    db.init_db()
    app = create_app(settings, start_worker=False)
    client = TestClient(app)

    post_id = client.post("/api/posts", json={"markdown": SAMPLE_MD}).json()["id"]
    variant = client.post(
        f"/api/posts/{post_id}/generate", json={"platforms": ["linkedin"]}
    ).json()[0]
    client.post(f"/api/variants/{variant['id']}/approve")
    client.post(
        "/api/slots",
        json={"variant_id": variant["id"], "scheduled_for": _iso_offset(-5)},
    )

    svc1 = PublishingService(db, settings)
    svc2 = PublishingService(db, settings)
    t1 = threading.Thread(target=svc1.run_once, kwargs={"worker_id": "w1"})
    t2 = threading.Thread(target=svc2.run_once, kwargs={"worker_id": "w2"})
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert len(client.get("/api/mock-posts").json()) == 1
    assert len(client.get("/api/history").json()) == 1


def test_probe6_adapter_swap_via_config_only(tmp_path: Path) -> None:
    # Swap telegram -> mock_x purely through configuration; zero code changes.
    swapped_settings = _make_settings(
        tmp_path,
        platform_adapters={
            "telegram": "mock_x",
            "discord": "mock_x",
            "x": "mock_x",
            "linkedin": "mock_linkedin",
        },
        telegram_bot_token="",  # proves real Telegram API is NOT touched
        telegram_chat_id="",
    )
    app = create_app(swapped_settings, start_worker=False)
    client = TestClient(app)

    config = client.get("/api/config").json()
    assert config["platform_adapters"]["telegram"] == "mock_x"

    post_id = client.post("/api/posts", json={"markdown": SAMPLE_MD}).json()["id"]
    variant = client.post(
        f"/api/posts/{post_id}/generate", json={"platforms": ["telegram"]}
    ).json()[0]
    client.post(f"/api/variants/{variant['id']}/approve")
    slot = client.post(
        "/api/slots",
        json={"variant_id": variant["id"], "scheduled_for": _iso_offset(-5)},
    ).json()

    run = client.post("/api/worker/run-once").json()
    assert run["processed"] == 1
    assert run["results"][0]["adapter"] == "mock_x"
    assert run["results"][0]["outcome"] == "success"

    mocks = client.get("/api/mock-posts").json()
    assert len(mocks) == 1
    assert mocks[0]["platform"] == "telegram"
    assert mocks[0]["adapter"] == "mock_x"

    preview_html = client.get(f"/mock-preview/{mocks[0]['id']}")
    assert preview_html.status_code == 200
    assert "mock_x (telegram)" in preview_html.text
