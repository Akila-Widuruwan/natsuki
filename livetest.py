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
import stickers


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


class _Sent:
    """Stands in for the message Telegram returns from reply_text."""

    def __init__(self, out: list[str], text: str, buttons: list[tuple[str, str]]) -> None:
        self._out = out
        self._buttons = buttons
        self._out.append(text)

    async def edit_text(self, text: str, **kwargs) -> None:
        # Mirrors the real flow: the placeholder becomes the answer in place.
        if self._out:
            self._out[-1] = text
        _collect_buttons(kwargs, self._buttons)

    async def delete(self) -> None:
        if self._out:
            self._out.pop()


def _collect_buttons(kwargs: dict, into: list[tuple[str, str]]) -> None:
    """Pull (label, url) pairs out of an InlineKeyboardMarkup, if present."""
    markup = kwargs.get("reply_markup")
    rows = getattr(markup, "inline_keyboard", None) or []
    into.clear()
    for row in rows:
        for btn in row:
            url = getattr(btn, "url", None)
            if url:
                into.append((getattr(btn, "text", ""), url))


class _Sticker:
    """Stands in for the sticker Message; the bot deletes it after answering."""

    async def delete(self) -> None:
        pass


class FakeMessage:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.buttons: list[tuple[str, str]] = []
        self.notes: list[str] = []
        self.reply_to_message = None
        self.entities = []

    async def reply_text(self, text: str, **kwargs) -> _Sent:
        _collect_buttons(kwargs, self.buttons)
        return _Sent(self.sent, text, self.buttons)

    async def reply_photo(self, photo, caption=None, **kwargs) -> None:
        # The real bot sends a banner with the reply as its caption.
        _collect_buttons(kwargs, self.buttons)
        self.sent.append(f"[banner] {caption or ''}")

    async def reply_sticker(self, file_id, **_kwargs) -> _Sticker:
        self.notes.append("[sticker 🤔 while thinking]")
        return _Sticker()

    async def reply_document(self, document=None, **kwargs) -> None:
        self.sent.append(f"[file {document}] {kwargs.get('caption') or ''}")

    async def reply_media_group(self, media=None, **kwargs) -> None:
        names = ", ".join(str(getattr(m, "media", "")) for m in (media or []))
        self.sent.append(f"[album {names}]")

    async def edit_text(self, text: str, **kwargs) -> None:
        if self.sent:
            self.sent[-1] = text
        _collect_buttons(kwargs, self.buttons)

    async def delete(self) -> None:
        self.sent.clear()
        self.buttons.clear()


class FakeUpdate:
    def __init__(self, chat: FakeChat, user: FakeUser, msg: FakeMessage) -> None:
        self.effective_chat = chat
        self.effective_user = user
        self.effective_message = msg


async def say(update: FakeUpdate, prompt: str, label: str) -> None:
    update.effective_message.sent.clear()
    update.effective_message.buttons.clear()
    update.effective_message.notes.clear()
    # Bypass the anti-spam gate so the test can fire several prompts quickly.
    bot._user_last.clear()
    bot._chat_last.clear()
    await bot._answer(update, None, prompt)  # type: ignore[arg-type]
    out = "\n".join(update.effective_message.sent) or "(no reply)"
    print(f"\n  you  > {prompt}")
    print(f"  nethu> {out}")
    for label_text, url in update.effective_message.buttons:
        print(f"  [btn] {label_text} -> {url}")
    for note in update.effective_message.notes:
        print(f"  {note}")


async def main() -> int:
    prompt = sys.argv[1] if len(sys.argv) > 1 else None

    # Use the cached pack so sticker sends (thinking sticker, [[sticker:..]])
    # behave like the real bot instead of being silently skipped.
    stickers.pack._load_cache()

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
