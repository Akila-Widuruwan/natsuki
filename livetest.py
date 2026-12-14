"""
End-to-end test of the real bot pipeline, without needing Telegram.

    python livetest.py
    python livetest.py "ඔයාට කොහොමද"

Runs the exact code that handles a group message - trigger detection, rate
gating, persona, Gemini failover, conversation memory, output cleanup and
chunking - and prints what Natsuki would have sent. Only the final Telegram
send is captured instead of transmitted, so this is safe to run any time.
"""

from __future__ import annotations

import asyncio
import sys

import bot
import config


class FakeChat:
    def __init__(self, chat_id: int, kind: str, title: str | None) -> None:
        self.id = chat_id
        self.type = kind
        self.title = title

    async def send_action(self, *_args, **_kwargs) -> None:
        pass


class FakeUser:
    def __init__(self, uid: int) -> None:
        self.id = uid
        self.first_name = "Tester"


class FakeMessage:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.reply_to_message = None
        self.entities = []

    async def reply_text(self, text: str, **_kwargs) -> None:
        self.sent.append(text)


class FakeUpdate:
    def __init__(self, chat: FakeChat, user: FakeUser, msg: FakeMessage) -> None:
        self.effective_chat = chat
        self.effective_user = user
        self.effective_message = msg


async def say(update: FakeUpdate, prompt: str, label: str) -> None:
    update.effective_message.sent.clear()
    # Bypass the anti-spam gate so the test can fire several prompts quickly.
    bot._user_last.clear()
    bot._chat_last.clear()
    await bot._answer(update, None, prompt)  # type: ignore[arg-type]
    out = "\n".join(update.effective_message.sent) or "(no reply)"
    print(f"\n  you  > {prompt}")
    print(f"  nethu> {out}")


async def main() -> int:
    prompt = sys.argv[1] if len(sys.argv) > 1 else None

    print("=" * 66)
    print(" Natsuki live pipeline test")
    print(f" keys {len(bot.pool.keys)} | models {', '.join(config.MODELS)}")
    print("=" * 66)

    chat = FakeChat(-1001234567890, "supergroup", "Anime Lovers Lanka")
    user = FakeUser(111222333)
    msg = FakeMessage()
    update = FakeUpdate(chat, user, msg)

    try:
        if prompt:
            await say(update, prompt, "custom")
        else:
            script = [
                "ඔයාට කොහොමද? අද මොකද කරන්නේ",
                "machan hondama anime ekak kiyanna",
                "Natsuki, ඒක බැලුවද? හොඳද?",
                "මගේ නම මතකද?",  # proves conversation memory is working
            ]
            for line in script:
                await say(update, line, "script")

        print("\n" + "-" * 66)
        print(f" stored messages : {bot.memory.total_messages()}")
        print(f" requests today  : {bot.pool.total_used_today()}/{bot.pool.capacity()}")
        print(f" last model      : {bot.gemini.last_model_used}")
        print("-" * 66)
    finally:
        await bot.gemini.aclose()
        bot.memory.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
