"""
Health check for the Natsuki bot.

    python check.py

Verifies, in order:
  1. config is complete
  2. the Telegram bot token is valid (getMe)
  3. every Gemini key works, and which model each key can reach
  4. the key-rotation state machine (offline, no network)

Safe to run any time - it makes only a handful of tiny requests.
"""

from __future__ import annotations

import asyncio
import sys

import httpx

import config
from gemini import GeminiClient, KeyPool

OK, BAD, WARN = "[ OK ]", "[FAIL]", "[WARN]"


def line() -> None:
    print("-" * 62)


async def check_telegram() -> bool:
    print("\n1) Telegram bot token")
    if not config.BOT_TOKEN:
        print(f"   {BAD} TELEGRAM_BOT_TOKEN is empty")
        return False
    async with httpx.AsyncClient(timeout=20) as http:
        try:
            r = await http.get(f"https://api.telegram.org/bot{config.BOT_TOKEN}/getMe")
            data = r.json()
        except Exception as exc:
            print(f"   {BAD} cannot reach Telegram: {exc}")
            return False
    if not data.get("ok"):
        print(f"   {BAD} {data.get('description', 'token rejected')}")
        return False
    me = data["result"]
    print(f"   {OK} @{me['username']}  (id {me['id']}, name '{me['first_name']}')")
    return True


async def check_gemini() -> bool:
    print("\n2) Gemini keys x models")
    if not config.API_KEYS:
        print(f"   {BAD} GEMINI_API_KEYS is empty - add at least one free key")
        return False

    pool = KeyPool(config.API_KEYS, config.DAILY_LIMIT_PER_KEY)
    client = GeminiClient(pool, config.MODELS, thinking="off")
    try:
        results = await client.probe()
    finally:
        await client.aclose()

    any_ok = False
    for model, info in results.items():
        if info["ok"]:
            any_ok = True
            print(f"   {OK} {model}")
        else:
            print(f"   {BAD} {model} -> {info['detail']}")

    print("\n   key states")
    for i, k in enumerate(pool.snapshot(), 1):
        mark = OK if k["state"] == "ready" else WARN
        extra = f" ({k['last_error']})" if k["last_error"] else ""
        print(f"   {mark} key {i}: {k['label']}  {k['state']}{extra}")

    if not any_ok:
        print(
            f"\n   {BAD} No model answered. Most common causes:\n"
            "        - key was copied with a trailing space or is not an AI Studio key\n"
            "        - the key's project has the Generative Language API disabled\n"
            "        - the model name is not available to that key"
        )
    return any_ok


async def check_rotation() -> bool:
    print("\n3) Key rotation state machine (offline)")
    from gemini import _self_test  # noqa: PLC0415

    try:
        await _self_test()
    except AssertionError as exc:
        print(f"   {BAD} {exc}")
        return False
    print(f"   {OK} failover, cooldown, dead-key and day-reset logic all behave")
    return True


async def main() -> int:
    print("Natsuki health check")
    line()

    problems = config.validate()
    if problems:
        print("Configuration problems:")
        for p in problems:
            print(f"   {BAD} {p}")
        line()

    tg_ok = await check_telegram()

    if not config.API_KEYS:
        print("\n2) Gemini keys x models")
        print(f"   {BAD} GEMINI_API_KEYS is empty - add your free key(s) to .env")
        print("\nSkipping Gemini checks until a key is configured.")
        line()
        return 1

    gm_ok = await check_gemini()
    rot_ok = await check_rotation()

    line()
    if tg_ok and gm_ok and rot_ok:
        print("Everything looks good. Start the bot with:  run.bat")
        return 0
    print("Fix the items marked [FAIL] above.")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(130)
