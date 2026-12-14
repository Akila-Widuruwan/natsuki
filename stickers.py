"""
Sticker support for the "Lucky Star" pack (luckystarnicole, 120 stickers).

How it works
------------
Gemini is asked to end a reply with a tag like `[[sticker:😅]]` when a sticker
would add expression. We strip that tag out of the text, look the emoji up in
the pack, and send the matching sticker as a separate message.

Why a tag instead of Gemini function-calling: a function call needs a second
round trip to get the actual reply text, which doubles quota use on a free-tier
key. The tag costs nothing extra and degrades gracefully.

file_id values are bot-specific, so the pack is always fetched with *this*
bot's token and cached on disk.
"""

from __future__ import annotations

import json
import random
import re
import time
from pathlib import Path

import httpx

import config

CACHE_PATH = config.DATA_DIR / f"stickers_{config.STICKER_PACK}.json"
CACHE_TTL = 7 * 24 * 3600  # refresh weekly; packs rarely change

# The model may write the tag with or without inner brackets / spacing.
TAG_RE = re.compile(r"\[\[\s*sticker\s*[:：]\s*([^\]\n]{1,40})\s*\]\]?", re.IGNORECASE)

# Emojis the pack does not have, mapped to the closest mood it does have.
# Without this, "😂" or "🥺" would find nothing and the sticker would be skipped.
SYNONYMS: dict[str, str] = {
    "😂": "😅", "🤣": "😅", "😆": "😅", "😬": "😅", "😰": "😅",
    "🥺": "😭", "😢": "😭", "💔": "😭", "🥲": "😭", "😞": "😭", "😭": "😭",
    "😍": "❤️", "🥰": "☺️", "💕": "❤️", "💖": "❤️", "💗": "❤️", "❤": "❤️",
    "😎": "😏", "😼": "😏", "🤭": "😏",
    "🤬": "😡", "😠": "😡", "😤": "💢", "💥": "💢",
    "😐": "😒", "😑": "😒", "🙄": "😒", "😶": "😒", "😕": "🤔", "🤨": "🤔",
    "😮": "😱", "😲": "😱", "😨": "😱", "🤯": "😱", "😧": "😱",
    "🫣": "😳", "😵": "😳", "😖": "😣", "😔": "😫", "🫠": "😫", "😥": "😫",
    "🥳": "😁", "🎉": "😁", "😄": "😀", "😃": "😀", "😺": "😀",
    "😘": "😉", "😗": "😋", "😛": "😝", "🤤": "😋", "🍽": "😋",
    "🤗": "🤲", "👏": "👐", "🙌": "👐", "✌": "👐", "🤷": "🤲",
    "💪": "👍", "👌": "👍", "✅": "👍", "🙆": "👍",
    "🙋": "👆", "👉": "👆", "☝": "👆", "👈": "👆",
    "🥱": "😴", "💤": "😴", "🛌": "🛏", "😪": "😪",
    "🔥": "‼️", "❗": "‼️", "❕": "‼️", "❔": "❓", "❓": "❓",
    "🙇": "🙏", "😇": "😇", "😈": "😈", "👹": "👿", "😡": "😡",
    "😩": "😩", "😫": "😫", "😒": "😒", "😣": "😣",
}

# Last resort: if nothing matches, use one of these expressive ones rather than
# sending no sticker at all.
FALLBACK = ["😅", "😊", "😳", "😭", "😁", "😱"]


def _norm(emoji: str) -> str:
    """Drop variation selectors so ❤️ and ❤ compare equal."""
    return emoji.replace("\ufe0f", "").replace("\ufe0e", "").strip()


class StickerPack:
    def __init__(self, name: str = config.STICKER_PACK) -> None:
        self.name = name
        self._by_emoji: dict[str, list[str]] = {}
        self._emoji_order: list[str] = []          # normalised keys, lookup order
        self._display: dict[str, str] = {}          # normalised -> original emoji
        self.loaded = False
        self.count = 0
        self.fetched_at = 0.0

    # -- loading ------------------------------------------------------------
    def _load_cache(self) -> bool:
        try:
            raw = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            items = raw.get("stickers") or []
            if not items:
                return False
            self._index(items)
            self.fetched_at = float(raw.get("fetched_at", 0))
            self.loaded = True
            return True
        except Exception:
            return False

    def _index(self, items: list[dict]) -> None:
        by_emoji: dict[str, list[str]] = {}
        order: list[str] = []
        display: dict[str, str] = {}
        for item in items:
            fid, emoji = item.get("file_id"), item.get("emoji") or ""
            if not fid or not emoji:
                continue
            key = _norm(emoji)
            if key not in by_emoji:
                by_emoji[key] = []
                order.append(key)
                # Keep the original form (with variation selector) for display,
                # so the model is shown "❤️" rather than a bare "❤".
                display[key] = emoji.strip()
            by_emoji[key].append(fid)
        self._by_emoji = by_emoji
        self._emoji_order = order
        self._display = display
        self.count = sum(len(v) for v in by_emoji.values())

    async def load(self, token: str, *, force: bool = False) -> bool:
        """Fetch from Telegram, falling back to the on-disk cache."""
        have_cache = self._load_cache()
        fresh = have_cache and (time.time() - self.fetched_at) < CACHE_TTL
        if have_cache and fresh and not force:
            return True

        try:
            async with httpx.AsyncClient(timeout=25) as http:
                resp = await http.get(
                    f"https://api.telegram.org/bot{token}/getStickerSet",
                    params={"name": self.name},
                )
                data = resp.json()
            if not data.get("ok"):
                raise RuntimeError(data.get("description", "getStickerSet failed"))
            items = [
                {"file_id": s["file_id"], "emoji": s.get("emoji", "")}
                for s in data["result"]["stickers"]
            ]
            self._index(items)
            self.fetched_at = time.time()
            self.loaded = True
            try:
                CACHE_PATH.write_text(
                    json.dumps(
                        {"name": self.name, "fetched_at": self.fetched_at, "stickers": items},
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            except Exception:
                pass
            return True
        except Exception:
            return have_cache

    # -- lookup -------------------------------------------------------------
    def emojis(self) -> list[str]:
        """Original emoji forms, in pack order (for display and prompts)."""
        return [self._display.get(k, k) for k in self._emoji_order]

    def pick(self, wanted: str) -> str | None:
        """Return one file_id for the closest available sticker."""
        if not self.loaded or not self._by_emoji:
            return None

        raw = (wanted or "").strip()
        key = _norm(raw)

        # 1) exact match, or an emoji we know contained in the tag
        if key in self._by_emoji:
            return random.choice(self._by_emoji[key])
        for known in self._emoji_order:
            if known and known in key:
                return random.choice(self._by_emoji[known])

        # 2) synonym -> closest mood in the pack
        for synonym, target in SYNONYMS.items():
            if _norm(synonym) and _norm(synonym) in key:
                target_key = _norm(target)
                if target_key in self._by_emoji:
                    return random.choice(self._by_emoji[target_key])

        # 3) any single character of the tag that matches a known emoji
        for ch in key:
            if ch in self._by_emoji:
                return random.choice(self._by_emoji[ch])

        # 4) last resort so the bot still shows some expression
        for fallback in FALLBACK:
            key_fb = _norm(fallback)
            if key_fb in self._by_emoji:
                return random.choice(self._by_emoji[key_fb])
        return random.choice([f for v in self._by_emoji.values() for f in v])

    def random_sticker(self) -> str | None:
        if not self.loaded:
            return None
        return self.pick(random.choice(FALLBACK))

    def prompt_block(self) -> str:
        """The emoji list handed to the model so it picks a real one."""
        if not self._emoji_order:
            return ""
        return " ".join(self.emojis())


pack = StickerPack()


def split_tag(text: str) -> tuple[str, str | None]:
    """
    Pull the sticker tag out of a reply.

    Returns (clean_text, emoji_or_None). Tolerates a missing bracket or stray
    spaces, and never leaves a half-eaten tag in the visible message.
    """
    if not text:
        return text, None

    match = TAG_RE.search(text)
    emoji = match.group(1).strip() if match else None

    clean = TAG_RE.sub("", text) if match else text
    # Belt and braces: a tag the model forgot to close would otherwise be shown
    # to the user. Drop everything from the broken marker to end of line.
    clean = re.sub(r"\[\[\s*sticker[^\n]*", "", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    return clean, (emoji or None)


# Phrases that mean "send me a sticker" - these bypass the anti-spam cooldown.
_REQUEST_RE = re.compile(
    r"sticker|ස්ටිකර්|stickers|emoji|ඉමෝජි|ඉමොජි", re.IGNORECASE
)


def is_requested(text: str) -> bool:
    return bool(_REQUEST_RE.search(text or ""))
