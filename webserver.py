"""
The tiny HTTP server the bot runs when hosted (Render, Fly, Railway, a VPS).

Two routes, nothing else:

    GET  /health    -> 200 with a small JSON status blob
    POST /telegram  -> Telegram's updates, handed to python-telegram-bot

Why not just use PTB's built-in `run_webhook()`? Because Render needs a health
endpoint it can hit, and this project wants the same URL to double as the
keep-alive target for uptime pingers. Owning the aiohttp app makes that
explicit instead of fighting PTB's tornado server for the root path.

Why a webhook at all, on Render specifically: a Free web service spins down
after 15 minutes without *inbound* traffic. A polling bot makes only outbound
calls, so nothing would ever wake it. An inbound webhook POST is exactly the
signal Render needs.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from aiohttp import web
from telegram import Update
from telegram.ext import Application

log = logging.getLogger("natsuki")

SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"


def build(
    *,
    app: Application | None,
    path: str,
    secret: str,
    status: Callable[[], dict[str, Any]],
) -> web.Application:
    """
    Create the aiohttp application.

    `status` is called on every health request so the JSON is always live
    rather than frozen at boot. `app` may be None in polling mode, where only
    /health is served and the webhook route is never reachable.
    """

    async def health(_request: web.Request) -> web.Response:
        try:
            payload = status()
        except Exception:  # a broken status blob must not fail the health check
            log.exception("health status failed")
            payload = {}
        payload["ok"] = True
        return web.json_response(payload)

    async def telegram(request: web.Request) -> web.Response:
        if app is None:
            raise web.HTTPNotFound()

        # Telegram is the only caller that knows this value. Anyone else gets
        # a 401 and never reaches the queue.
        if secret and request.headers.get(SECRET_HEADER) != secret:
            log.warning(
                "webhook rejected: bad secret from %s", request.remote
            )
            raise web.HTTPUnauthorized()

        try:
            data = await request.json()
        except Exception:
            log.warning("webhook got a non-JSON body")
            raise web.HTTPBadRequest()

        try:
            update = Update.de_json(data, app.bot)
        except Exception:
            # Valid JSON that is not a Telegram Update. Answer 200 anyway:
            # any non-2xx makes Telegram redeliver the same unparseable body
            # on a backoff loop, forever. Dropping it is the correct choice.
            log.warning("webhook got a body that is not an Update: %r", data)
            return web.Response(text="ignored")

        if update is None:
            return web.Response(text="ok")

        # Queue it and answer immediately. Telegram retries anything that takes
        # longer than its timeout, so never do the real work in here.
        await app.update_queue.put(update)
        return web.Response(text="ok")

    async def root(_request: web.Request) -> web.Response:
        # Browsers and Render's own checks both land here.
        return web.json_response(
            {"ok": True, "service": "natsuki", "hint": "GET /health"}
        )

    web_app = web.Application()
    web_app.router.add_get("/", root)
    web_app.router.add_get("/health", health)
    web_app.router.add_post(path, telegram)
    return web_app
