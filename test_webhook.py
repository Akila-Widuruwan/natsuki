"""
Tests for webhook mode - the code path Render will actually run.

    python test_webhook.py

No network and no Telegram: an aiohttp TestServer stands in for Render's
router, and we assert on the update queue instead of on a chat.

What these tests are really guarding against:
  - a missing/incorrect secret letting a stranger drive the bot
  - a slow handler making Telegram retry the same message forever
  - /health breaking, which would fail Render's health check and the deploy
"""

from __future__ import annotations

import asyncio
import json

from aiohttp.test_utils import TestClient, TestServer

import bot
import config
import webserver

_passed = 0
_failed = 0

SECRET = "test-secret-1234567890"
PATH = "/telegram"

# The smallest update that is still a valid Telegram Update object.
UPDATE = {
    "update_id": 900001,
    "message": {
        "message_id": 42,
        "date": 1765000000,
        "chat": {"id": -1004345825954, "type": "supergroup", "title": "Test"},
        "from": {"id": 111, "is_bot": False, "first_name": "Tester"},
        "text": "hello natsuki",
    },
}


def check(label: str, got, want) -> None:
    global _passed, _failed
    if got == want:
        _passed += 1
        print(f"  OK     {label}")
    else:
        _failed += 1
        print(f"  FAIL   {label}\n           got  {got!r}\n           want {want!r}")


def make_client(app) -> TestClient:
    return TestClient(TestServer(webserver.build(
        app=app,
        path=PATH,
        secret=SECRET,
        status=bot._status_blob,
    )))


async def test_routes() -> None:
    print("\nroutes and the secret")
    app = bot.build_app(webhook=True)
    client = make_client(app)
    await client.start_server()
    try:
        r = await client.get("/health")
        body = await r.json()
        check("GET /health -> 200", r.status, 200)
        check("health says ok", body.get("ok"), True)
        check("health reports mode", body.get("mode"), "webhook")
        check("health has keys_ready", "keys_ready" in body, True)

        r = await client.get("/")
        check("GET / -> 200", r.status, 200)

        # No secret at all.
        r = await client.post(PATH, json=UPDATE)
        check("POST without secret -> 401", r.status, 401)

        # Wrong secret.
        r = await client.post(
            PATH, json=UPDATE, headers={webserver.SECRET_HEADER: "wrong"}
        )
        check("POST with wrong secret -> 401", r.status, 401)

        # Correct secret but garbage body.
        r = await client.post(
            PATH, data=b"not json", headers={webserver.SECRET_HEADER: SECRET}
        )
        check("POST with bad JSON -> 400", r.status, 400)

        # Unknown path.
        r = await client.post(
            "/nope", json=UPDATE, headers={webserver.SECRET_HEADER: SECRET}
        )
        check("POST to unknown path -> 404", r.status, 404)
    finally:
        await client.close()


async def test_update_reaches_queue() -> None:
    print("\na valid update reaches the queue")
    app = bot.build_app(webhook=True)
    client = make_client(app)
    await client.start_server()
    try:
        # Drain anything left over from a previous test.
        while not app.update_queue.empty():
            app.update_queue.get_nowait()

        r = await client.post(
            PATH, json=UPDATE, headers={webserver.SECRET_HEADER: SECRET}
        )
        check("POST with secret -> 200", r.status, 200)

        got = await asyncio.wait_for(app.update_queue.get(), timeout=2)
        check("update_id preserved", got.update_id, UPDATE["update_id"])
        check("chat id preserved", got.effective_chat.id, -1004345825954)
        check("text preserved", got.effective_message.text, "hello natsuki")
        check("queue now empty", app.update_queue.empty(), True)
    finally:
        await client.close()


async def test_malformed_update() -> None:
    print("\nJSON that is not an Update must not crash the server")
    app = bot.build_app(webhook=True)
    client = make_client(app)
    await client.start_server()
    try:
        r = await client.post(
            PATH, json={"nonsense": True}, headers={webserver.SECRET_HEADER: SECRET}
        )
        check("still answers 200", r.status, 200)
        check("nothing queued", app.update_queue.empty(), True)
    finally:
        await client.close()


def test_url_and_secret() -> None:
    print("\nURL and secret derivation")

    class Patch:
        def __init__(self, **kw):
            self.kw, self.old = kw, {}

        def __enter__(self):
            for k, v in self.kw.items():
                self.old[k] = getattr(config, k)
                setattr(config, k, v)
            return self

        def __exit__(self, *_):
            for k, v in self.old.items():
                setattr(config, k, v)
            return False

    with Patch(WEBHOOK_URL="https://natsuki.onrender.com", WEBHOOK_PATH="/telegram"):
        check(
            "url joins base + path",
            bot.webhook_url(),
            "https://natsuki.onrender.com/telegram",
        )

    with Patch(WEBHOOK_URL="", WEBHOOK_PATH="/telegram"):
        check("no base url -> empty", bot.webhook_url(), "")

    with Patch(WEBHOOK_SECRET=""):
        s1 = bot.webhook_secret()
        s2 = bot.webhook_secret()
        check("derived secret is stable", s1, s2)
        check("derived secret is long enough", len(s1) >= 32, True)
        check(
            "derived secret uses only Telegram-legal chars",
            all(c.isalnum() or c in "-_" for c in s1),
            True,
        )

    with Patch(WEBHOOK_SECRET="explicit-value"):
        check("explicit secret wins", bot.webhook_secret(), "explicit-value")


def test_path_normalised() -> None:
    print("\nWEBHOOK_PATH is always rooted")
    check("config path starts with /", config.WEBHOOK_PATH.startswith("/"), True)


async def main_async() -> None:
    await test_routes()
    await test_update_reaches_queue()
    await test_malformed_update()


def main() -> int:
    print("=" * 60)
    print(" Natsuki webhook tests")
    print("=" * 60)
    test_url_and_secret()
    test_path_normalised()
    asyncio.run(main_async())

    print("\n" + "=" * 60)
    if _failed:
        print(f" {_failed} FAILED, {_passed} passed")
        return 1
    print(f" ALL PASS ({_passed})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
