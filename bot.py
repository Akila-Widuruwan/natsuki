"""
Natsuki (නෙතුකි) - a Sinhala-speaking anime group chat bot for Telegram.

Run with:   python bot.py
Setup:      see README.md
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import html
import logging
import os
import random
import re
import signal
import sys
import time
from logging.handlers import RotatingFileHandler

from aiohttp import web
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaDocument,
    LinkPreviewOptions,
    Update,
)
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, Conflict, Forbidden, RetryAfter, TelegramError
from telegram.ext import (
    Application,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import anilanka as site_info
import catalog
import config
import persona
import stickers
import subtitles
import welcome
import webserver
from gemini import (
    AllKeysExhausted,
    ContentBlocked,
    GeminiClient,
    KeyPool,
    ReplyTruncated,
    trim_partial,
)
from memory import Memory

# --------------------------------------------------------------------------
# Logging (UTF-8 safe - Windows consoles default to cp1252)
# --------------------------------------------------------------------------
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

log = logging.getLogger("natsuki")
log.setLevel(logging.INFO)
_fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", "%H:%M:%S")

_console = logging.StreamHandler(sys.stdout)
_console.setFormatter(_fmt)
log.addHandler(_console)

try:
    _file = RotatingFileHandler(
        config.LOG_PATH, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    _file.setFormatter(_fmt)
    log.addHandler(_file)
except Exception:
    _file = None

# Other modules (catalog, gemini, subtitles, ...) log through their own
# loggers, which propagate to the root logger - and root has no handlers, so
# their warnings only reached the console via logging.lastResort and never
# made it into the log file. Give them the same handlers so a failed site
# lookup or a Gemini hiccup leaves a trace in data/natsuki.log.
for _name in ("catalog", "gemini", "subtitles", "stickers", "memory"):
    _module_log = logging.getLogger(_name)
    _module_log.addHandler(_console)
    if _file is not None:
        _module_log.addHandler(_file)

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.WARNING)


class _DropConflict(logging.Filter):
    """
    Hide PTB's giant traceback for "another instance is polling" errors.

    Two copies of the bot polling the same token (PC + server) make Telegram
    answer 409 Conflict to the loser every few seconds. The situation is real
    but the 40-line traceback per retry is not useful - on_error() prints one
    readable, rate-limited warning instead.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info and isinstance(record.exc_info[1], Conflict):
            return False
        return True


logging.getLogger("telegram.ext._updater").addFilter(_DropConflict())

# --------------------------------------------------------------------------
# Runtime state
# --------------------------------------------------------------------------
memory = Memory()
pool = KeyPool(config.API_KEYS, config.DAILY_LIMIT_PER_KEY)
gemini = GeminiClient(pool, config.MODELS)

_user_last: dict[int, float] = {}
_chat_last: dict[int, float] = {}
_sticker_last: dict[int, float] = {}

# PM subtitle-channel backfill progress per admin (replies every N forwards).
_backfill_seen: dict[int, int] = {}

# Last time the "another instance is polling" warning was logged (monotonic).
_conflict_last = 0.0

# Trigger names, split by script.
_ASCII_TRIGGERS = [w for w in config.TRIGGER_WORDS if w.isascii()]
_SINHALA_TRIGGERS = [w for w in config.TRIGGER_WORDS if not w.isascii()]


def _latin_pattern(word: str) -> str:
    """
    A romanised name, tolerating a stretched final letter.

    "nethuki" -> nethuki, nethukii, nethukiii... which is how people actually
    type it. The "+" needs at least one, so "nethuk" on its own never matches.
    """
    if len(word) > 1 and word[-1].isalpha():
        return re.escape(word[:-1]) + re.escape(word[-1]) + "+"
    return re.escape(word)


# Lookarounds instead of \b: Sinhala letters count as word characters, so \b
# would refuse to match "nethuki" typed straight after a Sinhala word.
_LATIN_TRIGGER = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    + "|".join(_latin_pattern(w) for w in _ASCII_TRIGGERS)
    + r")(?![A-Za-z0-9])",
    re.IGNORECASE,
) if _ASCII_TRIGGERS else None

# The "Natsuki: ..." / "නෙතුකි: ..." prefix the model sometimes adds.
_NAME_PREFIX = re.compile(
    r"^\s*(?:"
    + "|".join(
        [_latin_pattern(w) for w in _ASCII_TRIGGERS]
        + [re.escape(w) for w in _SINHALA_TRIGGERS]
    )
    + r")\s*[:：\-–]\s*",
    re.IGNORECASE,
) if config.TRIGGER_WORDS else None

# Gemini occasionally leaks a word from another language into an otherwise
# Sinhala reply ("bận", "اولට"). These scripts are never legitimate here, so we
# drop the whole contaminated word rather than just the odd character.
# Sinhala (U+0D80-U+0DFF), Latin, Japanese titles, emoji are all kept.
_FOREIGN_CHARS = (
    "\u0370-\u03FF"  # Greek
    "\u0400-\u04FF"  # Cyrillic
    "\u0590-\u05FF"  # Hebrew
    "\u0600-\u06FF"  # Arabic
    "\u0750-\u077F"  # Arabic Supplement
    "\u0900-\u097F"  # Devanagari
    "\u0980-\u09FF"  # Bengali
    "\u0A00-\u0A7F"  # Gurmukhi
    "\u0A80-\u0AFF"  # Gujarati
    "\u0B80-\u0BFF"  # Tamil
    "\u0C00-\u0C7F"  # Telugu
    "\u0C80-\u0CFF"  # Kannada
    "\u0D00-\u0D7F"  # Malayalam
    "\u0E00-\u0E7F"  # Thai
    "\u0E80-\u0EFF"  # Lao
    "\u0F00-\u0FFF"  # Tibetan
    "\u1000-\u109F"  # Myanmar
    "\u1780-\u17FF"  # Khmer
    "\u1E00-\u1EFF"  # Latin Extended Additional (Vietnamese etc.)
    "\u3040-\u309F"  # Hiragana
    "\u30A0-\u30FF"  # Katakana
    "\u4E00-\u9FFF"  # CJK ideographs
    "\uAC00-\uD7AF"  # Hangul
)
# A whitespace-delimited token that contains at least one such character.
_FOREIGN_TOKEN = re.compile(rf"\S*[{_FOREIGN_CHARS}]+\S*")
_FOREIGN_RUN = re.compile(rf"[{_FOREIGN_CHARS}]+")


def _fix_token(token: str) -> str:
    """
    Clean one contaminated token.

    Foreign text is often glued straight onto a Sinhala word with no space
    ("පුළුවන්んですよね"), so we usually keep the Sinhala part and drop only the
    foreign characters. But when nothing meaningful survives - or only a tiny
    ASCII stub like "bn" from "bận" - the whole token is debris and goes.
    """
    rest = _FOREIGN_RUN.sub("", token)
    core = re.sub(r"[^\w]", "", rest)
    if not core or (core.isascii() and len(core) <= 3):
        return ""
    return rest


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def is_admin(update: Update) -> bool:
    user = update.effective_user
    chat = update.effective_chat
    if not user or not chat:
        return False
    if config.ADMIN_IDS:
        return user.id in config.ADMIN_IDS
    # No admins configured -> private chat only, so a group cannot hijack it.
    return chat.type == "private"


def _chat_allowed(update: Update) -> bool:
    """
    Is this chat one the bot is allowed to work in?

    Empty ALLOWED_CHAT_IDS means "no restriction", so an unconfigured bot still
    behaves exactly as before. Once a list is set, the bot is deaf everywhere
    else: no replies, no welcomes, no stickers, no commands.

    Admins keep private-chat access on purpose - that is where you run /stats
    and /keys without spamming the group.
    """
    chat = update.effective_chat
    if not chat:
        return False
    if not config.ALLOWED_CHAT_IDS:
        return True
    if chat.id in config.ALLOWED_CHAT_IDS:
        return True
    if config.SUBTITLE_CHAT_ID and chat.id == config.SUBTITLE_CHAT_ID:
        return True
    user = update.effective_user
    return bool(chat.type == "private" and user and user.id in config.ADMIN_IDS)


def _allowed_only(handler):
    """
    Drop the update silently unless the chat is on the whitelist.

    Applied at registration time in build_app(), so no handler can forget it.
    /id is deliberately left unwrapped - you need it to discover a chat id in
    the first place.
    """

    @functools.wraps(handler)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not _chat_allowed(update):
            return None
        return await handler(update, context)

    return wrapper


def _mentions_bot(update: Update, bot_username: str, bot_id: int) -> bool:
    msg = update.effective_message
    if not msg:
        return False

    # Reply to something the bot said
    reply = msg.reply_to_message
    if reply and reply.from_user and reply.from_user.id == bot_id:
        return True

    text = msg.text or ""
    for ent in msg.entities or []:
        if ent.type == "mention":
            if text[ent.offset : ent.offset + ent.length].lower() == f"@{bot_username}".lower():
                return True
        elif ent.type == "text_mention" and ent.user and ent.user.id == bot_id:
            return True
    return False


def _calls_name(text: str) -> bool:
    if _LATIN_TRIGGER and _LATIN_TRIGGER.search(text):
        return True
    return any(w in text.lower() for w in _SINHALA_TRIGGERS)


def _strip_trigger(text: str, bot_username: str) -> str:
    cleaned = re.sub(rf"@{re.escape(bot_username)}", "", text, flags=re.IGNORECASE)
    if _LATIN_TRIGGER:
        cleaned = _LATIN_TRIGGER.sub("", cleaned)
    for w in _SINHALA_TRIGGERS:
        cleaned = cleaned.replace(w, "")
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,.:;-")
    return cleaned or text.strip()


def _tidy(text: str) -> str:
    """Make model output safe to drop into a plain-text Telegram message."""
    # Strip markdown first, so "**Natsuki:** ..." can then lose its name prefix.
    text = text.replace("**", "").replace("__", "")
    if _NAME_PREFIX:
        text = _NAME_PREFIX.sub("", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)

    # Buddy-slang out, soft imperatives in.
    text = _deslang(text)
    text = _limit_soft_ko(text)

    # Scrub leaked foreign-script words, then tidy the gap they leave behind.
    if _FOREIGN_TOKEN.search(text):
        log.warning("scrubbed foreign script from reply")
        text = _FOREIGN_TOKEN.sub(lambda m: _fix_token(m.group(0)), text)

    # One shared whitespace cleanup for every substitution above.
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r" +([,.!?])", r"\1", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _chunks(text: str, size: int = config.MAX_TELEGRAM_CHARS) -> list[str]:
    if len(text) <= size:
        return [text]
    out, buf = [], ""
    for para in text.split("\n"):
        if len(buf) + len(para) + 1 > size:
            if buf:
                out.append(buf)
            while len(para) > size:
                out.append(para[:size])
                para = para[size:]
            buf = para
        else:
            buf = f"{buf}\n{para}" if buf else para
    if buf:
        out.append(buf)
    return out or [text[:size]]


def _keyboard(buttons: list[list[tuple[str, str]]] | None):
    """Turn (label, url) rows into a Telegram inline keyboard."""
    if not buttons:
        return None
    rows = [
        [InlineKeyboardButton(text=label, url=url) for label, url in row]
        for row in buttons
        if row
    ]
    return InlineKeyboardMarkup(rows) if rows else None


async def _send(
    msg,
    text: str,
    buttons: list[list[tuple[str, str]]] | None = None,
) -> None:
    """Reply in chunks, quoting the original when Telegram allows it."""
    parts = [p for p in _chunks(text) if p.strip()]
    for i, part in enumerate(parts):
        kwargs = {"link_preview_options": LinkPreviewOptions(is_disabled=True)}
        if i == 0:
            kwargs["do_quote"] = True
        if buttons and i == len(parts) - 1:
            kwargs["reply_markup"] = _keyboard(buttons)
        try:
            await msg.reply_text(part, **kwargs)
        except TypeError:
            # Older/newer PTB signature - retry with the bare minimum.
            await msg.reply_text(part)
        except BadRequest:
            await msg.reply_text(part)


# --------------------------------------------------------------------------
# "One sec, checking" placeholder
# --------------------------------------------------------------------------
# A catalogue lookup plus a second generation takes a few seconds. Silence for
# that long reads as "she ignored me", so we post a placeholder immediately and
# turn it into the real answer when the lookup lands.
# The placeholder is picked at random and greets the person who asked by name,
# so the same sentence never shows up twice in a row. Each entry is
# (with name, without name) - the plain form is used when Telegram gives us no
# first name. All of them are soft, spoken Sinhala with no slang.
_LOADING_LINES = (
    ("{name}, පොඩ්ඩක් ඉන්න... මන් පටස් ගාලා බලන්නම්",
     "පොඩ්ඩක් ඉන්න... මන් පටස් ගාලා බලන්නම්"),
    ("{name}, ටිකක් ඉන්න... මන් ඉක්මනට බලලා කියන්නම්",
     "ටිකක් ඉන්න... මන් ඉක්මනට බලලා කියන්නම්"),
    ("හ්ම්ම් {name}... පොඩ්ඩක් බලලා එන්නම්",
     "හ්ම්ම්... පොඩ්ඩක් බලලා එන්නම්"),
    ("{name} අනේ ටිකක් ඉන්න... මන් හොයලා බලන්නම්",
     "අනේ ටිකක් ඉන්න... මන් හොයලා බලන්නම්"),
    ("ඉන්න {name}... මන් බලලා කියන්නම්",
     "ඉන්න... මන් බලලා කියන්නම්"),
    ("{name}, ඔන්න මන් බලන්නම්... පොඩ්ඩක් ඉන්න",
     "ඔන්න මන් බලන්නම්... පොඩ්ඩක් ඉන්න"),
)
_LOADING_BASE = _LOADING_LINES[0][1]
# Telegram has no native spinner, so big dots grow one by one on the same
# message: "බලන්නම්" -> "බලන්නම් ●" -> "බලන්නම් ●●" -> "බලන්නම් ●●●"
_DOTS = ("", " ●", " ●●", " ●●●")
_DOT_EVERY = 1.0
# A 🤔 sticker under the placeholder while she checks the catalogue.
_THINKING_EMOJI = "🤔"

# Index of the last line used, so the next pick is always a different one.
_last_loading_pick = -1


def _asker_name(user) -> str:
    """The asker's first name, cleaned up for the placeholder. '' if missing."""
    raw = getattr(user, "first_name", None) or ""
    return " ".join(str(raw).split())[:24]


def _loading_line(name: str = "") -> str:
    """Pick a random placeholder line, never the same one twice in a row."""
    global _last_loading_pick
    name = (name or "").strip()
    choices = [i for i in range(len(_LOADING_LINES)) if i != _last_loading_pick]
    idx = random.choice(choices)
    _last_loading_pick = idx
    with_name, plain = _LOADING_LINES[idx]
    return with_name.format(name=name) if name else plain


def _loading_text(step: int = 0, base: str = "") -> str:
    return f"{base or _LOADING_BASE}{_DOTS[step % len(_DOTS)]}"


async def _send_loading(msg, base: str = ""):
    """Post the placeholder. Returns the Message, or None if it could not be sent."""
    try:
        return await msg.reply_text(
            _loading_text(0, base),
            do_quote=True,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    except Exception as exc:
        log.warning("loading message failed: %s", exc)
        return None


async def _send_thinking_sticker(msg):
    """Send a 🤔 sticker while she thinks. Returns the Message or None."""
    if not config.STICKERS_ENABLED or not stickers.pack.loaded:
        return None
    file_id = stickers.pack.pick(_THINKING_EMOJI)
    if not file_id:
        return None
    try:
        return await msg.reply_sticker(file_id, do_quote=True)
    except TypeError:
        try:
            return await msg.reply_sticker(file_id)
        except Exception as exc:
            log.warning("thinking sticker failed: %s", exc)
            return None
    except Exception as exc:
        log.warning("thinking sticker failed: %s", exc)
        return None


async def _drop_thinking_sticker(sticker_msg) -> None:
    """Remove the thinking sticker once the answer is ready."""
    if sticker_msg is None:
        return
    try:
        await sticker_msg.delete()
    except Exception:
        pass


async def _spin_loading(message, stop: asyncio.Event, base: str = "") -> None:
    """Grow the big dots while we work. Telegram has no native spinner."""
    i = 0
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=_DOT_EVERY)
            return
        except asyncio.TimeoutError:
            pass
        i += 1
        try:
            await message.edit_text(_loading_text(i, base))
        except Exception:
            # Message deleted, or rate limited - just stop animating.
            return


async def _finish_loading(loading, text: str, buttons) -> bool:
    """Turn the placeholder into the final answer. False means 'send a new one'."""
    if loading is None:
        return False
    try:
        await loading.edit_text(
            text,
            reply_markup=_keyboard(buttons),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        return True
    except Exception as exc:
        log.warning("could not edit loading message: %s", exc)
        return False


async def _drop_loading(loading) -> None:
    """Remove the placeholder when there is nothing to replace it with."""
    if loading is None:
        return
    try:
        await loading.delete()
    except Exception:
        pass


async def _stop_spinner(spinner, event: asyncio.Event) -> None:
    """Stop the hourglass flip before the placeholder is edited or deleted."""
    event.set()
    if spinner is None:
        return
    spinner.cancel()
    try:
        await spinner
    except (asyncio.CancelledError, Exception):
        pass


# Telegram caps a photo caption at 1024 characters. The replies are usually far
# shorter, but a long one must not make the whole photo send fail.
_CAPTION_LIMIT = 1024


def _split_caption(text: str, limit: int = _CAPTION_LIMIT) -> tuple[str, str]:
    """(caption, leftover) - leftover is empty unless the text is too long."""
    if len(text) <= limit:
        return text, ""
    cut = text.rfind("\n", 0, limit)
    if cut < limit // 2:
        cut = text.rfind(" ", 0, limit)
    if cut <= 0:
        cut = limit
    return text[:cut].rstrip(), text[cut:].strip()


async def _send_photo(msg, text: str, image: str, buttons=None) -> bool:
    """
    Send the anime banner with the reply as its caption.

    Returns False if Telegram refused the photo, so the caller can fall back to
    plain text - a broken image URL must never swallow the answer.
    """
    caption, rest = _split_caption(text)
    markup = _keyboard(buttons)
    try:
        await msg.reply_photo(
            photo=image,
            caption=caption,
            reply_markup=markup,
            do_quote=True,
        )
    except TypeError:
        # Signature drift between PTB versions.
        try:
            await msg.reply_photo(photo=image, caption=caption, reply_markup=markup)
        except Exception as exc:
            log.warning("banner send failed: %s", exc)
            return False
    except Exception as exc:
        log.warning("banner send failed: %s", exc)
        return False
    if rest:
        await _send(msg, rest)
    return True


async def _send_subtitle_files(msg, result: dict, text: str, buttons=None) -> bool:
    """
    Send the subtitle file(s) found in the channel index.

    One file: a normal document reply with the caption and the channel-post
    button. Several files (an album, or a batch): one media group - Telegram
    does not allow inline buttons on a media group, so the button rides on a
    tiny follow-up message instead.

    Returns False if Telegram refused the upload, so the caller can fall back
    to a plain text answer.
    """
    files = (result or {}).get("files") or []
    if not files:
        return False
    caption, rest = _split_caption(text)
    markup = _keyboard(buttons)

    if len(files) == 1:
        file_id = files[0]["file_id"]
        try:
            await msg.reply_document(
                document=file_id,
                caption=caption,
                reply_markup=markup,
                do_quote=True,
            )
        except TypeError:
            # Signature drift between PTB versions.
            try:
                await msg.reply_document(document=file_id, caption=caption, reply_markup=markup)
            except Exception as exc:
                log.warning("subtitle send failed: %s", exc)
                return False
        except Exception as exc:
            log.warning("subtitle send failed: %s", exc)
            return False
        if rest:
            await _send(msg, rest)
        return True

    media = [
        InputMediaDocument(
            media=f["file_id"],
            caption=caption if i == 0 else None,
        )
        for i, f in enumerate(files[: subtitles.MAX_FILES])
    ]
    try:
        await msg.reply_media_group(media=media, do_quote=True)
    except TypeError:
        try:
            await msg.reply_media_group(media=media)
        except Exception as exc:
            log.warning("subtitle album send failed: %s", exc)
            return False
    except Exception as exc:
        log.warning("subtitle album send failed: %s", exc)
        return False

    if markup:
        await _send(msg, "📢 Channel post එක බලන්න", buttons=buttons)
    if rest:
        await _send(msg, rest)
    return True


async def _typing(chat, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await chat.send_action(ChatAction.TYPING)
        except TelegramError:
            pass
        try:
            await asyncio.wait_for(stop.wait(), timeout=4.5)
        except asyncio.TimeoutError:
            continue


async def _send_html(msg, text: str) -> None:
    """Send with HTML (for member mentions / links), falling back to plain text."""
    try:
        await msg.reply_text(
            text,
            parse_mode=ParseMode.HTML,
            do_quote=False,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    except BadRequest:
        # Malformed entity in the generated text - degrade instead of failing.
        plain = html.unescape(re.sub(r"<[^>]+>", "", text))
        await msg.reply_text(plain)


async def _send_html_to(bot, chat_id: int, text: str) -> None:
    """HTML message straight to a chat, when there is no message to reply to."""
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    except BadRequest:
        plain = html.unescape(re.sub(r"<[^>]+>", "", text))
        await bot.send_message(chat_id=chat_id, text=plain)


# Buddy-slang and blunt imperatives make her sound like one of the boys instead
# of a cute girl. The persona forbids them, but Gemini still slips them in, so
# we clean up the visible reply.
#
# NOTE: regex \b is useless here. Sinhala anusvara (ං) and virama (්) are
# combining marks, which Python does not count as word characters - so \b lands
# in the wrong place, missing "බන්," while matching inside "බංකුවේ". We build
# explicit lookarounds over the whole Sinhala block instead.
_SINHALA_BLOCK = "\u0D80-\u0DFF\u200d"
_WORD_CHARS = f"A-Za-z0-9{_SINHALA_BLOCK}"
_NOT_BEFORE = f"(?<![{_WORD_CHARS}])"
_NOT_AFTER = f"(?![{_WORD_CHARS}])"


def _word(*words: str) -> re.Pattern[str]:
    """Whole-word match that understands Sinhala combining marks."""
    alternation = "|".join(words)
    return re.compile(f"{_NOT_BEFORE}(?:{alternation}){_NOT_AFTER}")


_DESLANG: list[tuple[re.Pattern[str], str]] = [
    # male-to-male vocatives -> drop entirely
    (_word("මචං", "මචන්", "බං", "බන්", "යකෝ", "බොස්", "මචංලා"), ""),
    (_word("අඩෝ"), "අනේ"),
    # blunt imperatives -> the soft "-න්නකෝ" form
    (_word("කාපන්"), "කන්නකෝ"),
    (_word("බීපන්"), "බොන්නකෝ"),
    (_word("බලාපන්", "බලපන්"), "බලන්නකෝ"),
    (_word("කියාපන්", "කියපන්"), "කියන්නකෝ"),
    (_word("අහපන්"), "අහන්නකෝ"),
    (_word("දාපන්"), "දාන්නකෝ"),
    (_word("එවපන්"), "එවන්නකෝ"),
    (_word("කරපන්"), "කරන්නකෝ"),
    (_word("යාපන්"), "යන්නකෝ"),
    (_word("ගනිපන්"), "ගන්නකෝ"),
    (_word("ඉඳපන්"), "ඉන්නකෝ"),
]


def _deslang(text: str) -> str:
    """Swap buddy-slang and rough imperatives for soft, cute Sinhala."""
    for pattern, replacement in _DESLANG:
        text = pattern.sub(replacement, text)
    return text


# "-න්නකෝ" is warm, but if every reply ends with it the bot sounds robotic and
# syrupy. Two guards:
#   1. at most one per reply
#   2. only some of those survive - the rest drop to plain "-න්න", which is
#      still polite and grammatically identical, just less sing-song.
# Prompting alone could not fix this; the model kept returning to it.
_SOFT_KO = re.compile(rf"([{_SINHALA_BLOCK}]+න්න(?:ම්)?)කෝ")
_SOFT_KO_KEEP = 0.45


def _limit_soft_ko(text: str) -> str:
    seen = 0

    def repl(match: re.Match[str]) -> str:
        nonlocal seen
        seen += 1
        if seen == 1 and random.random() < _SOFT_KO_KEEP:
            return match.group(0)
        return match.group(1)

    return _SOFT_KO.sub(repl, text)


def _gate(user_id: int, chat_id: int) -> str | None:
    """Return a canned message when this request should be refused."""
    now = time.monotonic()
    if now - _user_last.get(user_id, 0.0) < config.USER_COOLDOWN:
        return persona.MSG_RATE_LIMIT
    if now - _chat_last.get(chat_id, 0.0) < config.CHAT_COOLDOWN:
        return persona.MSG_CHAT_LIMIT
    return None


def _touch(user_id: int, chat_id: int) -> None:
    now = time.monotonic()
    _user_last[user_id] = now
    _chat_last[chat_id] = now


# --------------------------------------------------------------------------
# Core reply path
# --------------------------------------------------------------------------
async def _maybe_sticker(msg, chat_id: int, emoji: str, user_text: str) -> bool:
    """
    Send a sticker matching `emoji`, unless it would be spam.

    An explicit "send a sticker" request always goes through; a sticker Natsuki
    chose herself is rate-limited per chat so she cannot machine-gun the group.
    """
    if not config.STICKERS_ENABLED or not stickers.pack.loaded:
        return False

    requested = stickers.is_requested(user_text)
    now = time.monotonic()
    if not requested and (now - _sticker_last.get(chat_id, 0.0)) < config.STICKER_COOLDOWN:
        return False

    file_id = stickers.pack.pick(emoji)
    if not file_id:
        return False

    try:
        await msg.reply_sticker(file_id, do_quote=True)
    except TypeError:
        await msg.reply_sticker(file_id)
    except BadRequest:
        log.warning("sticker rejected by Telegram (stale file_id?)")
        return False
    except TelegramError as exc:
        log.warning("sticker send failed: %s", exc)
        return False

    _sticker_last[chat_id] = now
    memory.bump("stickers")
    return True


async def _subtitle_request(history: list[dict], prompt: str) -> catalog.Request | None:
    """
    Turn a message that asks for subtitles into a [[sub:...]] request.

    A tiny dedicated prompt (short system text, no persona) keeps this cheap
    and far more reliable than hoping the chat model remembers the tag. When
    even that fails, the English title is pulled straight out of the message.
    Never raises: on any failure the caller simply falls back to the normal
    first generation.
    """
    raw = ""
    try:
        raw = await gemini.generate(
            system=subtitles.CLASSIFY_PROMPT,
            history=history[-4:],
            user_text=prompt[:1000],
        )
    except Exception as exc:  # noqa: BLE001 - classify must never break a reply
        log.warning("subtitle classify failed: %s", exc)
    _, req = catalog.split_request(raw or "")
    if req is not None and req.kind == "sub":
        if subtitles.parse_request(req.value).title:
            return req
        # The model answered with no title (e.g. "[[sub:- | - | - | -]]"):
        # try the title in the message itself, otherwise ask which anime.
        title = subtitles.extract_title(prompt)
        if title:
            return catalog.Request("sub", subtitles.build_value(title, prompt))
        return req
    title = subtitles.extract_title(prompt)
    if title:
        log.info("subtitle classify fell back to extracted title=%r", title)
        return catalog.Request("sub", subtitles.build_value(title, prompt))
    return None


async def _answer(update: Update, context: ContextTypes.DEFAULT_TYPE, prompt: str) -> None:
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not chat or not user:
        return

    blocked = _gate(user.id, chat.id)
    if blocked:
        await _send(msg, blocked)
        return

    if not pool.available():
        await _send(msg, persona.MSG_QUOTA)
        return

    _touch(user.id, chat.id)

    stop = asyncio.Event()
    typing_task = asyncio.create_task(_typing(chat, stop))
    loading = None
    spinner = None
    thinking = None
    spin_stop = asyncio.Event()

    try:
        history = memory.history(chat.id)
        system = persona.system_prompt(chat.title)

        # A message that mentions subtitles is a subtitle request. Route it to
        # the subtitle index straight away: the chat model sometimes forgets
        # the [[sub:...]] tag and answers "the site shows subtitles with the
        # video, no separate files", which is wrong - the files are in the
        # channel. Classifying it here costs one tiny call and cannot miss.
        sub_hint = subtitles.configured() and subtitles.looks_like_request(prompt)
        request = None
        text = ""
        if sub_hint:
            request = await _subtitle_request(history, prompt)
        if request is None:
            try:
                text = await gemini.generate(
                    system=system,
                    history=history,
                    user_text=prompt[:4000],
                )
            except ReplyTruncated as exc:
                # Every model hit the token cap mid-sentence. A trimmed partial
                # still beats an error bubble.
                log.warning("reply cut off at token cap - sending trimmed partial")
                text = trim_partial(exc.partial)
            text = _tidy(text)

            # [[site:Title]] means she is asking for a real catalogue lookup,
            # and [[genre:Action]] for a genre listing. She cannot see the
            # site, so we search it and let her answer again with the live
            # result in front of her. Only these questions pay for this
            # second call.
            text, request = catalog.split_request(text)

            # The hint says subtitle, but the model went for a site lookup:
            # send it to the subtitle index anyway, with the same title.
            if sub_hint and request is not None and request.kind == "site":
                log.info(
                    "subtitle hint converted site tag %r to a subtitle lookup",
                    request.value,
                )
                request = catalog.Request(
                    "sub", subtitles.build_value(request.value, prompt)
                )
                text = ""
        lookup = None
        # Set when a subtitle lookup found files to send with the answer.
        document = None
        fallback = ""
        buttons: list[list[tuple[str, str]]] = []
        if request:
            # Answer instantly with a placeholder - the lookup plus the second
            # generation take a few seconds and silence looks like a dud.
            loading_base = _loading_line(_asker_name(user))
            loading = await _send_loading(msg, loading_base)
            if loading is not None:
                spinner = asyncio.create_task(
                    _spin_loading(loading, spin_stop, loading_base)
                )
            thinking = await _send_thinking_sticker(msg)
            try:
                if request.kind == "genre":
                    genre = await catalog.by_genre(request.value)
                    log.info(
                        "genre lookup genre=%r ok=%s items=%d",
                        request.value,
                        genre["ok"],
                        len(genre.get("items") or []),
                    )
                    block = catalog.genre_prompt_block(request.value, genre)
                    buttons = catalog.genre_buttons(genre)
                    fallback = catalog.fallback_text("genre", request.value, genre)
                elif request.kind == "sub":
                    sub = subtitles.resolve(request.value)
                    log.info(
                        "subtitle lookup value=%r reason=%s files=%d",
                        request.value,
                        sub["reason"],
                        len(sub.get("files") or []),
                    )
                    block = subtitles.prompt_block(sub)
                    buttons = subtitles.buttons_for(sub)
                    fallback = subtitles.fallback_caption(sub)
                    if sub["reason"] == "ok" and sub.get("files"):
                        document = sub
                else:
                    lookup = await catalog.lookup(request.value)
                    log.info(
                        "site lookup q=%r ok=%s hit=%s",
                        request.value,
                        lookup["ok"],
                        (lookup["hit"] or {}).get("title"),
                    )
                    block = catalog.prompt_block(request.value, lookup)
                    buttons = catalog.buttons_for(lookup)
                    fallback = catalog.fallback_text("site", request.value, lookup)
                try:
                    text = await gemini.generate(
                        system=system + block,
                        history=history,
                        user_text=prompt[:4000],
                    )
                except ReplyTruncated:
                    # A half-sentence is not acceptable here: the lookup already
                    # knows the facts, so answer from them instead.
                    log.warning(
                        "reply cut off at token cap after %s lookup - using built-in answer",
                        request.kind,
                    )
                    text = fallback
                text = _tidy(text)
                # She was told not to, but strip a repeated tag just in case.
                text, _ = catalog.split_request(text)
                if not text:
                    # The lookup already succeeded, so the facts and buttons are
                    # known - answer from them instead of a "no idea" message.
                    log.warning(
                        "empty reply after %s lookup - using built-in answer",
                        request.kind,
                    )
                    text = fallback
            finally:
                await _stop_spinner(spinner, spin_stop)
                spinner = None
                # The thinking sticker has done its job once the answer is here.
                await _drop_thinking_sticker(thinking)
                thinking = None

        # Pull the [[sticker:😅]] tag out before anything is shown.
        text, sticker_emoji = stickers.split_tag(text)

        # Links ride on the keyboard, where the model cannot drop or misspell
        # them. Drop the same URLs from the text so they are not shown twice.
        if buttons:
            text = catalog.strip_links(
                text, [url for row in buttons for _, url in row]
            )
        else:
            text = catalog.ensure_link(text, (lookup or {}).get("hit"))

        if not text and fallback:
            text = fallback

        if not text and not sticker_emoji:
            await _drop_loading(loading)
            await _send(msg, persona.MSG_EMPTY)
            return

        memory.add(chat.id, "user", prompt[:4000])
        if text:
            memory.add(chat.id, "assistant", text)
        memory.bump("replies")

        if text:
            sent = False
            if document:
                # Subtitle files found in the channel index. A text message
                # cannot be edited into a document, so the placeholder goes and
                # the file(s) take its place.
                await _drop_loading(loading)
                loading = None
                sent = await _send_subtitle_files(msg, document, text, buttons)
            image = ((lookup or {}).get("hit") or {}).get("image")
            if not sent and image:
                # The banner turns the reply into a card. A text message cannot
                # be edited into a photo, so the placeholder goes and the photo
                # takes its place.
                await _drop_loading(loading)
                loading = None
                sent = await _send_photo(msg, text, image, buttons)
            if not sent:
                # The placeholder becomes the answer: no second message, no
                # leftover "checking" bubble in the chat.
                if not await _finish_loading(loading, text, buttons):
                    await _send(msg, text, buttons=buttons)
        elif loading is not None:
            await _drop_loading(loading)

        if sticker_emoji and await _maybe_sticker(msg, chat.id, sticker_emoji, prompt):
            log.info("sticker chat=%s emoji=%s", chat.id, sticker_emoji)

        log.info(
            "reply chat=%s user=%s model=%s chars=%d",
            chat.id, user.id, gemini.last_model_used, len(text),
        )

    except ContentBlocked:
        await _drop_loading(loading)
        await _send(msg, persona.MSG_BLOCKED)
    except AllKeysExhausted as exc:
        log.warning("all keys exhausted: %s", exc)
        await _drop_loading(loading)
        await _send(msg, persona.MSG_QUOTA)
    except asyncio.TimeoutError:
        log.warning("gemini timeout")
        await _drop_loading(loading)
        await _send(msg, persona.MSG_ERROR)
    except Exception:
        log.exception("generation failed")
        await _drop_loading(loading)
        await _send(msg, persona.MSG_ERROR)
    finally:
        await _stop_spinner(spinner, spin_stop)
        stop.set()
        typing_task.cancel()
        try:
            await typing_task
        except (asyncio.CancelledError, Exception):
            pass


# --------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if chat and chat.type == "private":
        await update.effective_message.reply_text(
            f"හායි! මම {config.BOT_NAME_SI} ({config.BOT_NAME}) 🌸\n\n"
            f"මම {site_info.CREDIT_LINE}.\n\n"
            "මට සිංහලෙන් කතා කරන්න පුළුවන්. anime, manga, ඕන දෙයක් ගැන අහන්න.\n"
            f"{site_info.SITE_NAME} site එක ගැනත් ඕන ප්‍රශ්නයක් අහන්න — බලන්න, request "
            "කරන්න, save කරන්න හැටි මම දන්නවා 😊\n\n"
            "Group එකක මාව හඳුනාගන්න නම් @mention කරන්න, මගේ message එකකට reply කරන්න, "
            "නැත්නම් \"නෙතුකි\" කියලා කතා කරන්න.\n\n"
            "/site - site link ටික\n"
            "/help - විධාන බලන්න",
            do_quote=False,
        )
    else:
        await _send(update.effective_message, f"මම ආවා! 🌸 මම {config.BOT_NAME_SI}. මොකද ඕන?")


async def cmd_site(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _send(
        update.effective_message,
        f"🌸 {site_info.SITE_NAME}\n\n"
        f"Watch anime: {site_info.SITE_URL}\n"
        f"Request an anime: {site_info.SITE_URL}/request\n"
        f"My List: {site_info.SITE_URL}/my-list\n"
        f"Sign in: {site_info.SITE_URL}/login\n"
        f"Updates: {site_info.CHANNEL_URL}\n\n"
        f"{site_info.CREDIT_LINE}",
    )


# --------------------------------------------------------------------------
# Welcome messages (greet new members, editable by admins)
# --------------------------------------------------------------------------
# A custom welcome is captured from a real message: an admin replies to it
# with /setwelcome. Text/caption formatting, GIF/photo/video and URL buttons
# all travel into the welcome. It lives in the settings table of the memory
# DB, so it survives restarts and /reset and travels with data/.
WELCOME_KEY = welcome.KEY
WELCOME_LEGACY_KEY = welcome.LEGACY_KEY

# A join can reach us twice when the bot is an admin: once as a
# new_chat_members service message and once as a chat_member update. Greet
# each person once inside a short window so they never get two hellos.
_WELCOMED_TTL = 120.0
_welcomed_recent: dict[tuple[int, int], float] = {}


def _mark_welcomed(chat_id: int, user_id: int) -> bool:
    """True the first time we greet someone; False for a duplicate event."""
    now = time.monotonic()
    for key, ts in list(_welcomed_recent.items()):
        if now - ts > _WELCOMED_TTL:
            _welcomed_recent.pop(key, None)
    key = (chat_id, user_id)
    if key in _welcomed_recent:
        return False
    _welcomed_recent[key] = now
    return True


def _welcome_spec() -> dict:
    """The saved welcome (reply-captured spec or old plain template), or {}."""
    spec = welcome.loads(memory.get_setting(WELCOME_KEY))
    if spec:
        return spec
    legacy = memory.get_setting(WELCOME_LEGACY_KEY).strip()
    if legacy:
        return welcome.legacy_spec(legacy)
    return {}


def _builtin_welcome(user, chat_title: str, bot_username: str) -> str:
    """One of the built-in greetings, filled for this member."""
    raw_name = (getattr(user, "first_name", None) or "").strip()
    shown = html.escape(raw_name or "හොඳ මිතුරා")
    mention = f'<a href="tg://user?id={user.id}">{shown}</a>'
    return site_info.welcome_text(
        mention=mention,
        chat_title=html.escape(chat_title or "අපේ group"),
        bot_username=bot_username,
    )


def _welcome_payload(user, chat_title: str, bot_username: str, spec: dict) -> dict:
    return welcome.render(
        spec,
        user_id=user.id,
        first_name=getattr(user, "first_name", None) or "",
        chat_title=chat_title or "",
        bot_username=bot_username,
    )


def _welcome_plain_fallback(text_html: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text_html))


async def _send_welcome(msg, user, chat_title: str, bot_username: str,
                        spec: dict) -> None:
    """Greet one member as a reply to `msg` (not quoting it)."""
    if not spec:
        await _send_html(msg, _builtin_welcome(user, chat_title, bot_username))
        return
    p = _welcome_payload(user, chat_title, bot_username, spec)
    kb = _keyboard(p["buttons"])
    kind = p["kind"]
    caption = p["text"] or None
    try:
        if kind == "photo":
            await msg.reply_photo(photo=p["file_id"], caption=caption,
                                  parse_mode=ParseMode.HTML, reply_markup=kb,
                                  do_quote=False)
        elif kind == "animation":
            await msg.reply_animation(animation=p["file_id"], caption=caption,
                                      parse_mode=ParseMode.HTML, reply_markup=kb,
                                      do_quote=False)
        elif kind == "video":
            await msg.reply_video(video=p["file_id"], caption=caption,
                                  parse_mode=ParseMode.HTML, reply_markup=kb,
                                  do_quote=False)
        else:
            await msg.reply_text(
                p["text"], parse_mode=ParseMode.HTML, reply_markup=kb,
                do_quote=False,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
    except BadRequest as exc:
        log.warning("welcome send failed (%s) - falling back to plain text", exc)
        await msg.reply_text(_welcome_plain_fallback(p["text"]))


async def _send_welcome_to(bot, chat_id: int, user, chat_title: str,
                           bot_username: str, spec: dict) -> None:
    """Same welcome, sent straight to a chat (no message to reply to)."""
    if not spec:
        await _send_html_to(bot, chat_id, _builtin_welcome(user, chat_title, bot_username))
        return
    p = _welcome_payload(user, chat_title, bot_username, spec)
    kb = _keyboard(p["buttons"])
    kind = p["kind"]
    caption = p["text"] or None
    try:
        if kind == "photo":
            await bot.send_photo(chat_id=chat_id, photo=p["file_id"], caption=caption,
                                 parse_mode=ParseMode.HTML, reply_markup=kb)
        elif kind == "animation":
            await bot.send_animation(chat_id=chat_id, animation=p["file_id"],
                                     caption=caption, parse_mode=ParseMode.HTML,
                                     reply_markup=kb)
        elif kind == "video":
            await bot.send_video(chat_id=chat_id, video=p["file_id"], caption=caption,
                                 parse_mode=ParseMode.HTML, reply_markup=kb)
        else:
            await bot.send_message(
                chat_id=chat_id, text=p["text"], parse_mode=ParseMode.HTML,
                reply_markup=kb,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
    except BadRequest as exc:
        log.warning("welcome send failed (%s) - falling back to plain text", exc)
        await bot.send_message(chat_id=chat_id, text=_welcome_plain_fallback(p["text"]))


def _is_group_member(member) -> bool:
    """Is this ChatMember state 'in the group' (including a restricted member)?"""
    status = getattr(member, "status", "") or ""
    if status in ("member", "administrator", "creator"):
        return True
    return status == "restricted" and bool(getattr(member, "is_member", False))


async def on_new_members(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Greet people who join, and introduce herself when she is added."""
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not chat:
        return

    joined = list(msg.new_chat_members or [])
    if not joined:
        return
    log.info("join event chat=%s (%s) members=%d", chat.id, chat.title, len(joined))

    bot_just_added = any(m.id == context.bot.id for m in joined)

    # She was added somewhere she is not supposed to be. Say so once, quietly,
    # then stay silent there forever. Nothing else in this handler may run.
    if not _chat_allowed(update):
        if bot_just_added:
            log.warning(
                "added to a chat outside ALLOWED_CHAT_IDS: %s (%s) - ignoring it",
                chat.id, chat.title,
            )
            await _send(msg, site_info.wrong_group_text())
        else:
            log.info("join ignored: chat=%s is not in ALLOWED_CHAT_IDS", chat.id)
        return

    if not config.WELCOME_ENABLED:
        log.info("welcome skipped: WELCOME_ENABLED is off")
        return

    bot_username = context.bot.username or ""

    # Was the bot itself just added?
    if bot_just_added:
        await _send_html(msg, site_info.bot_added_text(bot_username=bot_username))
        return

    # Bulk joins (e.g. someone adding their alt accounts) - cap it so we do not
    # flood the group with a dozen greetings.
    humans = [m for m in joined if not m.is_bot][:3]
    if not humans:
        log.info("welcome skipped: only bots joined chat=%s", chat.id)
        return
    spec = _welcome_spec()
    for member in humans:
        if not _mark_welcomed(chat.id, member.id):
            log.info("welcome skipped: user=%s already greeted just now", member.id)
            continue
        await _send_welcome(msg, member, chat.title or "", bot_username, spec)
        log.info("welcomed user=%s in chat=%s", member.id, chat.id)


async def on_member_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Greet joins that arrive as a chat_member update instead of a service message.

    Groups with "approve new members" (join requests) and some invite flows
    report a join only this way, and Telegram sends chat_member updates only to
    admin bots. A normal join can arrive both ways - _mark_welcomed dedupes.
    """
    change = update.chat_member
    chat = update.effective_chat
    if not change or not chat:
        return
    new_member = change.new_chat_member
    user = new_member.user if new_member else None
    if not user or user.is_bot:
        return
    old_in = _is_group_member(change.old_chat_member) if change.old_chat_member else False
    if old_in or not _is_group_member(new_member):
        return

    log.info(
        "member joined chat=%s (%s) user=%s via chat_member",
        chat.id, chat.title, user.id,
    )
    if not _chat_allowed(update):
        log.info("join ignored: chat=%s is not in ALLOWED_CHAT_IDS", chat.id)
        return
    if not config.WELCOME_ENABLED:
        log.info("welcome skipped: WELCOME_ENABLED is off")
        return
    if not _mark_welcomed(chat.id, user.id):
        log.info("welcome skipped: user=%s already greeted just now", user.id)
        return
    await _send_welcome_to(
        context.bot, chat.id, user, chat.title or "",
        context.bot.username or "", _welcome_spec(),
    )
    log.info("welcomed user=%s in chat=%s", user.id, chat.id)


async def cmd_welcome(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Preview the welcome message without needing someone to join."""
    if not is_admin(update):
        return
    user = update.effective_user
    chat = update.effective_chat
    msg = update.effective_message
    spec = _welcome_spec()
    kind = "custom" if spec else "default"
    await _send(
        msg,
        f"Welcome message preview ({kind}) 👇\n\n"
        "වෙනස් කරන්න: message එකකට reply කරලා /setwelcome\n"
        "Default ටිකට ආපහු යන්න: /resetwelcome",
    )
    await _send_welcome(
        msg, user, chat.title or "test group", context.bot.username or "", spec
    )


def _welcome_help() -> str:
    lines = [
        "✏️ Welcome message එක වෙනස් කරන්න දෙවිදිහක් තියෙනවා:",
        "",
        "1) ඔයා හදපු message එකකට (text, GIF, photo, video — buttons තිබුණත්) "
        "reply කරලා /setwelcome එවන්න.",
        "   Formatting, GIF, photo, buttons ඔක්කොම ඒ විදිහටම අලුත් මෙම්බර්ලාට යවනවා.",
        "",
        "2) නැත්නම් එකපාරම text එකක් ලියන්න: /setwelcome <message>",
        "",
        "Message එකේ මේවා තැන අනුව auto replace වෙනවා (දාපු තැනට විතරයි):",
        "  අලුත් මෙම්බර්ව tag කරන්න ඕන තැනට {mention} දාන්න — නැත්නම් tag වෙන්නේ නැහැ.",
    ]
    for token, desc in welcome.PLACEHOLDERS:
        lines.append(f"  {token} - {desc}")
    lines += [
        "",
        "උදාහරණය:",
        "/setwelcome {mention} ආයුබෝවන්! {chat} එකට සාදරයෙන් පිළිගන්නවා 🌸",
        "",
        "/welcome - preview එක බලන්න",
        "/resetwelcome - default messages ටිකට ආපහු යන්න",
    ]
    return "\n".join(lines)


async def cmd_setwelcome(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Save a welcome (admin only).

    Reply to a message with /setwelcome to use that message - its text or
    caption, formatting, GIF/photo/video and URL buttons. Or write
    /setwelcome <text> for a plain-text welcome.
    """
    if not is_admin(update):
        return
    msg = update.effective_message
    replied = getattr(msg, "reply_to_message", None)
    if replied is not None:
        spec, error = welcome.parse_message(replied)
        if spec is None:
            await _send(msg, error)
            return
        memory.set_setting(WELCOME_KEY, welcome.dumps(spec))
        memory.delete_setting(WELCOME_LEGACY_KEY)
        log.info(
            "welcome spec updated by admin=%s kind=%s buttons=%d",
            update.effective_user.id, spec["kind"],
            sum(len(row) for row in spec["buttons"]),
        )
    else:
        parts = (msg.text or "").split(None, 1)
        body = parts[1].strip() if len(parts) > 1 else ""
        if not body:
            await _send(msg, _welcome_help())
            return
        if len(body) > welcome.MAX_TEXT:
            await _send(
                msg,
                f"අනේ මේක ටිකක් දිග වැඩියි ({len(body)} characters). "
                f"{welcome.MAX_TEXT} characters ට අඩුවෙන් එවන්න 🌸",
            )
            return
        memory.set_setting(WELCOME_LEGACY_KEY, body)
        memory.delete_setting(WELCOME_KEY)
        log.info(
            "welcome template updated by admin=%s (%d chars)",
            update.effective_user.id, len(body),
        )
    await _send(
        msg,
        "✅ Welcome message එක save කළා! දැන් අලුත් මෙම්බර්ලාට මේක යවනවා 👇",
    )
    await _send_welcome(
        msg, update.effective_user,
        update.effective_chat.title or "test group",
        context.bot.username or "", _welcome_spec(),
    )


async def cmd_resetwelcome(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Drop the custom welcome and go back to the built-in messages."""
    if not is_admin(update):
        return
    msg = update.effective_message
    removed = memory.delete_setting(WELCOME_KEY)
    if memory.delete_setting(WELCOME_LEGACY_KEY):
        removed = True
    if removed:
        log.info("welcome template reset by admin=%s", update.effective_user.id)
        await _send(msg, "හරි! Custom welcome message එක අයින් කරලා default ඒවට ආපහු දැම්මා 🌸")
    else:
        await _send(msg, "දැනට custom welcome message එකක් නැහැ — default ඒවම යවනවා 🌸")


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lines = [
        f"*{config.BOT_NAME_SI} ({config.BOT_NAME})* 🌸",
        f"_{site_info.CREDIT_LINE}_",
        "",
        "/site - site link ටික",
        "/sub <anime> <episode> - subtitle file එකක් හොයන්න",
        "/sticker - sticker එකක් එවන්න",
        "/reset - මගේ මතකය මකන්න",
        "/id - chat ID එක බලන්න",
        "/ping - මම ඉන්නවද බලන්න",
    ]
    if is_admin(update):
        lines += [
            "",
            "*Admin*",
            "/stats - usage සාරාංශය",
            "/keys - API key තත්ත්වය",
            "/models - model chain එක",
            "/welcome - welcome message එක preview කරන්න",
            "/setwelcome - message එකකට reply කරලා welcome එක set කරන්න",
            "/resetwelcome - default welcome ටිකට ආපහු යන්න",
            "/stickers - sticker pack එකේ තත්ත්වය",
            "`/subs` - subtitle index status (PM)",
            "`/scan` - subtitle channel එක ආයේ scan කරන්න (PM)",
        ]
    text = "\n".join(lines)
    try:
        await update.effective_message.reply_text(text, parse_mode=ParseMode.MARKDOWN)
    except BadRequest:
        await update.effective_message.reply_text(text.replace("*", "").replace("_", ""))


async def cmd_sticker(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send a test sticker. /sticker 😭 for a specific mood."""
    msg = update.effective_message
    chat = update.effective_chat

    if not config.STICKERS_ENABLED or not stickers.pack.loaded:
        await _send(msg, "sticker pack එක load වෙලා නෑ 😅")
        return

    wanted = " ".join(context.args).strip() if context.args else ""
    file_id = stickers.pack.pick(wanted) if wanted else stickers.pack.random_sticker()
    if not file_id:
        await _send(msg, "sticker එකක් හොයාගන්න බැරි උනා 😅")
        return

    try:
        await msg.reply_sticker(file_id, do_quote=True)
    except TypeError:
        await msg.reply_sticker(file_id)
    except BadRequest:
        await _send(msg, "Telegram ඒක reject කළා 😅 (pack එක refresh කරන්න වෙයි)")
        return
    _sticker_last[chat.id] = time.monotonic()


async def cmd_stickers(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin: sticker pack status."""
    if not is_admin(update):
        return
    p = stickers.pack
    if not p.loaded:
        await _send(update.effective_message, "pack not loaded")
        return
    emojis = " ".join(p.emojis())
    await _send(
        update.effective_message,
        f"*Sticker pack*\n"
        f"name: {p.name}\n"
        f"stickers: {p.count} in {len(p.emojis())} moods\n"
        f"enabled: {config.STICKERS_ENABLED}\n"
        f"cooldown: {config.STICKER_COOLDOWN:.0f}s\n"
        f"sent: {memory.bump('stickers', 0)}\n\n"
        f"{emojis}",
    )


# --------------------------------------------------------------------------
# Subtitle channel backfill (old posts forwarded from the channel to the bot)
# --------------------------------------------------------------------------
def _pm_admin(update: Update) -> bool:
    chat = update.effective_chat
    return bool(chat and chat.type == "private" and is_admin(update))


def _forward_origin(msg) -> tuple[int | None, int | None]:
    """(channel id, original message id) of a message forwarded from a channel."""
    origin = getattr(msg, "forward_origin", None)
    chat = getattr(origin, "chat", None)
    chat_id = getattr(chat, "id", None)
    msg_id = getattr(origin, "message_id", None)
    if chat_id is None:
        # Older Bot API field names, kept as a fallback.
        fwd_chat = getattr(msg, "forward_from_chat", None)
        chat_id = getattr(fwd_chat, "id", None)
        msg_id = getattr(msg, "forward_from_message_id", None)
    return chat_id, msg_id


def _epoch(value) -> int:
    """Telegram dates arrive as datetime (or a plain timestamp in tests)."""
    if hasattr(value, "timestamp"):
        return int(value.timestamp())
    return int(value or 0)


async def on_pm_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Index old subtitle posts forwarded from the subtitle channel to the bot.

    The Bot API cannot read a channel's history, so an admin forwards old
    posts here in PM. The forward keeps the original channel id + message id,
    which is what the "Channel post" link needs. Never talks to Gemini.
    """
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not chat or not user or chat.type != "private" or not is_admin(update):
        return

    origin_chat_id, origin_msg_id = _forward_origin(msg)
    if not (
        config.SUBTITLE_CHAT_ID
        and origin_chat_id == config.SUBTITLE_CHAT_ID
        and origin_msg_id
        and msg.document is not None
    ):
        return

    doc = msg.document
    subtitles.index_post(
        chat_id=origin_chat_id,
        message_id=int(origin_msg_id),
        file_id=doc.file_id,
        file_name=doc.file_name or "",
        mime_type=doc.mime_type or "",
        file_size=doc.file_size or 0,
        caption=msg.caption or "",
        date=_epoch(getattr(getattr(msg, "forward_origin", None), "date", None))
        or _epoch(getattr(msg, "date", None)),
        album_id=getattr(msg, "media_group_id", None),
    )
    seen = _backfill_seen.get(user.id, 0) + 1
    _backfill_seen[user.id] = seen
    if seen == 1 or seen % 25 == 0:
        st = subtitles.stats()
        await msg.reply_text(
            f"\U0001f4e5 Indexing subtitle posts\u2026 {st['albums']} posts / "
            f"{st['count']} files so far."
        )


async def on_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Index new subtitle posts from the subtitle channel.

    The bot is an admin there, so Telegram delivers every channel post. No AI,
    no reply - just store the file so a subtitle request can find it later.
    """
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not chat or not config.SUBTITLE_CHAT_ID:
        return
    if chat.id != config.SUBTITLE_CHAT_ID or msg.document is None:
        return
    doc = msg.document
    subtitles.index_post(
        chat_id=chat.id,
        message_id=msg.message_id,
        file_id=doc.file_id,
        file_name=doc.file_name or "",
        mime_type=doc.mime_type or "",
        file_size=doc.file_size or 0,
        caption=msg.caption or "",
        date=_epoch(getattr(msg, "date", None)),
        album_id=getattr(msg, "media_group_id", None),
    )
    log.info(
        "indexed subtitle post chat=%s msg=%s file=%r",
        chat.id, msg.message_id, doc.file_name,
    )


async def cmd_subs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin, PM: subtitle index status + how to backfill old posts."""
    if not _pm_admin(update):
        return
    msg = update.effective_message
    if not config.SUBTITLE_CHAT_ID:
        await msg.reply_text("SUBTITLE_CHAT_ID is not set.")
        return
    st = subtitles.stats()
    lines = [
        "*Subtitle index*",
        f"channel: {config.SUBTITLE_CHAT_ID}",
        f"posts: {st['albums']} | files: {st['count']}",
    ]
    if st["last"]:
        lines.append(
            "last indexed: " + time.strftime("%Y-%m-%d %H:%M", time.localtime(st["last"]))
        )
    if st["samples"]:
        lines.append("recent: " + " · ".join(s[:40] for s in st["samples"][:3]))
    cursor = subtitles.get_cursor()
    if cursor:
        lines.append(f"scan cursor: #{cursor}")
    lines.append("")
    lines.append("New posts are indexed automatically.")
    lines.append("/scan - re-read the channel for posts the bot missed while it was down")
    lines.append("Old posts: forward them from the channel to me here in PM.")
    text = "\n".join(lines)
    try:
        await msg.reply_text(text, parse_mode=ParseMode.MARKDOWN)
    except BadRequest:
        await msg.reply_text(text.replace("*", ""))


# --------------------------------------------------------------------------
# /scan - recover subtitle posts the bot missed while it was down
# --------------------------------------------------------------------------
# The Bot API cannot list a channel's history, but a bot that is an admin in
# the channel can ask Telegram to forward any message by its id
# (forwardMessage). So the scan walks the channel's message ids in order:
# every unseen post is forwarded to the admin's PM (and deleted at once, so
# the chat only flickers) and the document in the reply is indexed. Ids that
# do not exist ("message to forward not found") are skipped; a run of misses
# means the end of the channel has been reached.
SCAN_MISS_LIMIT = 12        # consecutive missing ids = end of the channel
SCAN_MISS_LIMIT_FULL = 30   # ...but be more patient on a full rescan
SCAN_MAX_IDS = 1000         # safety cap per run
SCAN_PAUSE = 0.08           # seconds between forwards (stay under flood limits)
_scan_running = False


def _scan_album(mid: int, caption: str, date: int, last: dict | None) -> tuple[str, bool]:
    """
    Album id for one scanned post, plus whether that album has a caption.

    forwardMessage brings an album back one file at a time with no
    media_group_id, so the album is rebuilt from the posts themselves:
    consecutive message ids, close in time, that share the caption or continue
    an album whose caption sat on the first item.
    """
    if last and mid == last["mid"] + 1 and abs(date - last["date"]) <= 20:
        if caption and caption == last["caption"]:
            return last["album"], True
        if not caption and last["captioned"]:
            return last["album"], True
    return f"m{mid}", bool(caption)


async def _pause(seconds: float) -> None:
    """Sleep between scan requests (a separate function so tests can skip it)."""
    await asyncio.sleep(seconds)


def _retry_seconds(exc) -> float:
    """RetryAfter.retry_after is an int or a timedelta depending on the version."""
    value = getattr(exc, "retry_after", 1)
    if hasattr(value, "total_seconds"):
        return float(value.total_seconds())
    try:
        return float(value)
    except (TypeError, ValueError):
        return 1.0


async def _safe_delete(api, chat_id: int, message_id: int) -> None:
    """Delete a forwarded probe message; never raise."""
    for _ in range(3):
        try:
            await api.delete_message(chat_id=chat_id, message_id=message_id)
            return
        except RetryAfter as exc:
            await _pause(_retry_seconds(exc) + 0.5)
        except TelegramError:
            return


async def _edit_status(status, text: str) -> None:
    if status is None:
        return
    try:
        await status.edit_text(text)
    except TelegramError:
        pass


async def _scan_channel(
    api, pm_chat_id: int, status, start: int, miss_limit: int = SCAN_MISS_LIMIT
) -> dict:
    """Walk the subtitle channel from message id `start` and index unseen posts."""
    global _scan_running
    _scan_running = True
    chat = int(config.SUBTITLE_CHAT_ID)
    indexed = subtitles.message_ids(chat)
    probe = max(1, int(start))
    misses = 0
    checked = 0
    skipped = 0
    new_files = 0
    new_albums: set[str] = set()
    last: dict | None = None
    error = ""
    try:
        while checked < SCAN_MAX_IDS:
            if probe in indexed:
                # Already known: no API call needed, just keep walking.
                misses = 0
                checked += 1
                last = None
                subtitles.set_cursor(probe, chat)
                probe += 1
                continue

            try:
                sent = await api.forward_message(
                    chat_id=pm_chat_id,
                    from_chat_id=chat,
                    message_id=probe,
                    disable_notification=True,
                )
            except RetryAfter as exc:
                await _pause(_retry_seconds(exc) + 0.5)
                continue
            except BadRequest as exc:
                text = str(exc).lower()
                # Service messages (channel created / photo changed / pinned)
                # exist as message ids but Telegram refuses to forward them.
                # Skip them like a missing id - they are not an error.
                if "can't be forwarded" in text or "cannot be forwarded" in text:
                    skipped += 1
                    misses += 1
                    checked += 1
                    if misses >= miss_limit:
                        break
                    probe += 1
                    continue
                # Only "this id has no message" means we are past the end of
                # the channel. "chat not found" / "not enough rights" is a real
                # problem and must stop the scan with a visible error.
                if (
                    "message to forward not found" in text
                    or "message not found" in text
                    or "message_id_invalid" in text
                ):
                    misses += 1
                    checked += 1
                    if misses >= miss_limit:
                        break
                    probe += 1
                    continue
                error = str(exc)
                break
            except TelegramError as exc:
                error = str(exc)
                break

            misses = 0
            checked += 1
            subtitles.set_cursor(probe, chat)
            await _safe_delete(api, pm_chat_id, sent.message_id)

            doc = getattr(sent, "document", None)
            if doc is not None:
                caption = (getattr(sent, "caption", None) or "").strip()
                origin = getattr(sent, "forward_origin", None)
                date = _epoch(getattr(origin, "date", None)) or _epoch(
                    getattr(sent, "date", None)
                )
                album, captioned = _scan_album(probe, caption, date, last)
                subtitles.index_post(
                    chat_id=chat,
                    message_id=probe,
                    file_id=doc.file_id,
                    file_name=doc.file_name or "",
                    mime_type=doc.mime_type or "",
                    file_size=doc.file_size or 0,
                    caption=caption,
                    date=date,
                    album_id=album,
                )
                indexed.add(probe)
                new_files += 1
                new_albums.add(album)
                last = {
                    "mid": probe,
                    "caption": caption,
                    "date": date,
                    "album": album,
                    "captioned": captioned,
                }
            else:
                last = None
            probe += 1

            if checked % 20 == 0:
                st = subtitles.stats(chat)
                await _edit_status(
                    status,
                    f"\U0001f50d Scanning the subtitle channel\u2026 checked up to #{probe - 1}\n"
                    f"found {new_files} new file(s) \u00b7 index now "
                    f"{st['albums']} posts / {st['count']} files",
                )
            await _pause(SCAN_PAUSE)
    finally:
        _scan_running = False

    return {
        "start": max(1, int(start)),
        "end": probe - 1 if checked else max(1, int(start)) - 1,
        "checked": checked,
        "skipped": skipped,
        "new_files": new_files,
        "new_posts": len(new_albums),
        "error": error,
        "cursor": subtitles.get_cursor(chat),
    }


async def _run_scan(
    api, pm_chat_id: int, status, start: int, miss_limit: int = SCAN_MISS_LIMIT
) -> None:
    """Run a scan and write the result into the status message."""
    try:
        res = await _scan_channel(api, pm_chat_id, status, start, miss_limit)
    except Exception as exc:  # never let a background task die silently
        log.exception("subtitle scan crashed")
        await _edit_status(status, f"\u26a0\ufe0f Scan failed: {exc}")
        return

    st = subtitles.stats()
    lines = []
    if res["error"]:
        lines.append(f"\u26a0\ufe0f Scan stopped: {res['error']}")
    else:
        lines.append("\u2705 Scan done")
    lines.append(f"checked message ids #{res['start']}\u2013#{res['end']} ({res['checked']})")
    if res["new_files"]:
        lines.append(f"new: {res['new_posts']} post(s) / {res['new_files']} file(s)")
    elif not res["error"]:
        lines.append("nothing new - the index is already up to date")
    if res.get("skipped"):
        lines.append(
            f"skipped: {res['skipped']} message(s) Telegram won't forward "
            "(service posts like 'channel created' / 'photo changed')"
        )
    lines.append(f"index: {st['albums']} posts / {st['count']} files")
    if res["error"]:
        lines.append("fix the problem and run /scan again")
    log.info(
        "subtitle scan done start=%s end=%s checked=%s skipped=%s new_files=%s error=%r",
        res["start"], res["end"], res["checked"], res.get("skipped", 0),
        res["new_files"], res["error"],
    )
    await _edit_status(status, "\n".join(lines))


async def cmd_scan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Admin, PM: re-read the subtitle channel and index anything missed while
    the bot was down.

    `/scan`     continue right after the last scan
    `/scan all` walk the whole channel from the first message (fills old gaps)
    """
    if not _pm_admin(update):
        return
    msg = update.effective_message
    chat = update.effective_chat
    if not config.SUBTITLE_CHAT_ID:
        await msg.reply_text("SUBTITLE_CHAT_ID is not set.")
        return
    if _scan_running:
        await msg.reply_text("A scan is already running - give me a moment to finish it.")
        return

    args = [str(a).lower() for a in (getattr(context, "args", None) or [])]
    full = any(a in ("all", "full") for a in args)
    start = 1 if full else subtitles.get_cursor() + 1
    miss_limit = SCAN_MISS_LIMIT_FULL if full else SCAN_MISS_LIMIT
    st = subtitles.stats()
    status = await msg.reply_text(
        f"\U0001f50d Scanning the subtitle channel from message #{start}\u2026\n"
        "Each post is forwarded here for a split second and deleted right away, "
        "so this chat may flicker - that is normal.\n"
        f"index now: {st['albums']} posts / {st['count']} files"
    )
    coro = _run_scan(context.bot, chat.id, status, start, miss_limit)
    app = getattr(context, "application", None)
    if app is not None and hasattr(app, "create_task"):
        app.create_task(coro)
    else:
        await coro


# --------------------------------------------------------------------------
# /sub - public subtitle lookup command (anyone in the group, no AI)
# --------------------------------------------------------------------------
async def cmd_sub(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    `/sub <anime> [season] [episode] [language]` - anyone in the group.

    A deterministic, AI-free shortcut to the same subtitle index the chat
    lookup uses: parse the text, search locally, send the file(s) with the
    channel-post button. No Gemini call, so it costs nothing per use.
    """
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not chat or not user:
        return

    raw = " ".join(str(a) for a in (getattr(context, "args", None) or [])).strip()
    if not raw:
        await _send(
            msg,
            "මොන subtitle එකද ඕන? මෙහෙම ලියන්න 🌸\n"
            "/sub Solo Leveling episode 3\n"
            "/sub Jujutsu Kaisen S2 E5 English\n"
            "/sub Frieren complete",
        )
        return

    refusal = _gate(user.id, chat.id)
    if refusal:
        await _send(msg, refusal)
        return
    _touch(user.id, chat.id)

    if "|" in raw:
        # Canonical form typed by hand: "Solo Leveling | S1 | E3 | Sinhala"
        value = raw
    else:
        title = subtitles.extract_title(raw)
        value = subtitles.build_value(title, raw) if title else raw

    result = subtitles.resolve(value)
    log.info(
        "sub command user=%s value=%r reason=%s files=%d",
        user.id, value, result["reason"], len(result.get("files") or []),
    )
    text = subtitles.command_caption(result)
    buttons = subtitles.buttons_for(result)
    if result["reason"] == "ok" and result.get("files"):
        if await _send_subtitle_files(msg, result, text, buttons):
            return
    await _send(msg, text, buttons=buttons)


async def cmd_reset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    n = memory.clear(update.effective_chat.id)
    await _send(update.effective_message, f"හරි, මගේ මතකය මැකුවා 🧹 ({n} messages)")


async def cmd_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    user = update.effective_user
    await update.effective_message.reply_text(
        f"chat_id: {chat.id}\nchat_type: {chat.type}\nyour_id: {user.id}"
    )


async def cmd_ping(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ready = len(pool.available())
    await _send(
        update.effective_message,
        f"මම ඉන්නවා! 🌸\n"
        f"keys ready: {ready}/{len(pool.keys)}\n"
        f"last model: {gemini.last_model_used or '-'}\n"
        f"version: {config.BOT_VERSION}",
    )


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        return
    used = pool.total_used_today()
    cap = pool.capacity()
    pct = (used / cap * 100) if cap else 0
    lines = [
        "*Natsuki stats*",
        f"messages stored: {memory.total_messages()}",
        f"replies sent: {memory.bump('replies', 0)}",
        f"requests today: {used}/{cap} ({pct:.0f}%)",
        f"models: {', '.join(config.MODELS)}",
        f"group mode: {config.GROUP_MODE}",
        f"version: {config.BOT_VERSION}",
        f"triggers: {', '.join(config.TRIGGER_WORDS)}",
    ]
    try:
        await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)
    except BadRequest:
        await update.effective_message.reply_text("\n".join(lines).replace("*", ""))


async def cmd_keys(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        return
    rows = ["*API keys*"]
    for i, k in enumerate(pool.snapshot(), 1):
        rows.append(
            f"{i}. `{k['label']}` — {k['state']} | {k['used']}/{pool.daily_limit} | ok {k['ok']} fail {k['fail']}"
        )
        if k["last_error"]:
            rows[-1] += f"\n    _{k['last_error']}_"
    text = "\n".join(rows)
    try:
        await update.effective_message.reply_text(text, parse_mode=ParseMode.MARKDOWN)
    except BadRequest:
        await update.effective_message.reply_text(re.sub(r"[`*_]", "", text))


async def cmd_models(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        return
    await update.effective_message.reply_text(
        "Model chain (first that works wins):\n"
        + "\n".join(f"{i}. {m}" for i, m in enumerate(config.MODELS, 1))
        + f"\n\nthinking: {config.THINKING}\nlast used: {gemini.last_model_used or '-'}"
    )


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not msg.text or not chat:
        return
    # Channels (the subtitle channel) are index-only: never chat there.
    if chat.type == "channel":
        return

    bot_user = context.bot
    bot_username = bot_user.username or ""
    bot_id = bot_user.id

    text = msg.text.strip()
    if not text or text.startswith("/"):
        return

    # Decide whether we are being spoken to.
    if chat.type == "private":
        prompt = text
    elif config.GROUP_MODE == "always":
        prompt = _strip_trigger(text, bot_username) if _calls_name(text) else text
    elif _mentions_bot(update, bot_username, bot_id) or _calls_name(text):
        prompt = _strip_trigger(text, bot_username)
    else:
        return

    await _answer(update, context, prompt)


def _warn_conflict() -> None:
    """One readable line per minute instead of a traceback every few seconds."""
    global _conflict_last
    now = time.monotonic()
    if now - _conflict_last < 60.0:
        return
    _conflict_last = now
    log.warning(
        "Conflict: another copy of the bot is polling this token - only ONE may "
        "run at a time (stop the PC copy or the server copy). Retrying..."
    )


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    err = context.error
    if isinstance(err, Forbidden):
        log.warning("blocked by user")
        return
    if isinstance(err, Conflict):
        _warn_conflict()
        return
    log.error("handler error: %s", err, exc_info=err)


# --------------------------------------------------------------------------
# Boot
# --------------------------------------------------------------------------
# Kept at module scope so the health server task is not garbage collected
# while it runs alongside polling.
_health_task: asyncio.Task | None = None


async def _post_init(app: Application) -> None:
    me = await app.bot.get_me()
    log.info("logged in as @%s (%s) id=%s", me.username, me.first_name, me.id)
    log.info("models: %s", " -> ".join(config.MODELS))
    log.info("keys: %d | capacity: %d req/day", len(pool.keys), pool.capacity())
    log.info("group mode: %s", config.GROUP_MODE)
    log.info("version: %s | triggers: %s", config.BOT_VERSION, ", ".join(config.TRIGGER_WORDS))
    if config.ALLOWED_CHAT_IDS:
        log.info(
            "locked to %d chat(s): %s",
            len(config.ALLOWED_CHAT_IDS),
            ", ".join(str(c) for c in sorted(config.ALLOWED_CHAT_IDS)),
        )
        if not config.ADMIN_IDS:
            log.warning(
                "ALLOWED_CHAT_IDS is set but ADMIN_USER_IDS is empty - admin "
                "commands will be unreachable. Add your user id to ADMIN_USER_IDS."
            )
    else:
        log.warning("ALLOWED_CHAT_IDS is empty - the bot answers in ANY chat")

    if config.STICKERS_ENABLED:
        ok = await stickers.pack.load(config.BOT_TOKEN)
        if ok:
            log.info(
                "stickers: %d in %d moods from '%s'",
                stickers.pack.count, len(stickers.pack.emojis()), stickers.pack.name,
            )
        else:
            log.warning("sticker pack failed to load - stickers disabled this run")

    # Polling mode on a host: open the health port so the platform can see the
    # process is alive. Without this a perfectly healthy polling bot looks like
    # a dead deploy to anything that scans $PORT.
    if config.BOT_MODE != "webhook" and config.health_server_enabled():
        global _health_task
        _health_task = asyncio.create_task(_start_health_only())
        log.info("health port enabled on 0.0.0.0:%d (polling mode)", config.PORT)


async def _start_health_only() -> None:
    """Serve /health next to polling. No webhook route - polling handles that."""
    runner = web.AppRunner(
        webserver.build(
            app=None, path="/unused", secret="", status=_status_blob
        )
    )
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", config.PORT).start()
    try:
        await asyncio.Event().wait()  # run until the process dies
    finally:
        await runner.cleanup()


async def _post_shutdown(app: Application) -> None:
    await gemini.aclose()
    memory.close()


def build_app(webhook: bool = False) -> Application:
    builder = (
        Application.builder()
        .token(config.BOT_TOKEN)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .concurrent_updates(True)
    )
    if webhook:
        # No updater: we receive updates over HTTP and push them into the
        # queue ourselves. Leaving the updater on would start long-polling
        # too, and Telegram refuses to allow both at once.
        builder = builder.updater(None)
    app = builder.build()

    app.add_handler(CommandHandler("start", _allowed_only(cmd_start)))
    app.add_handler(CommandHandler("help", _allowed_only(cmd_help)))
    app.add_handler(CommandHandler("site", _allowed_only(cmd_site)))
    app.add_handler(CommandHandler("reset", _allowed_only(cmd_reset)))
    # /id stays open in every chat - it is how you discover a chat id to add
    # to ALLOWED_CHAT_IDS in the first place. It costs nothing and reveals
    # only the id of whoever asked.
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CommandHandler("ping", _allowed_only(cmd_ping)))
    app.add_handler(CommandHandler("stats", _allowed_only(cmd_stats)))
    app.add_handler(CommandHandler("keys", _allowed_only(cmd_keys)))
    app.add_handler(CommandHandler("models", _allowed_only(cmd_models)))
    app.add_handler(CommandHandler("welcome", _allowed_only(cmd_welcome)))
    app.add_handler(CommandHandler("setwelcome", _allowed_only(cmd_setwelcome)))
    app.add_handler(CommandHandler("resetwelcome", _allowed_only(cmd_resetwelcome)))
    app.add_handler(CommandHandler("sticker", _allowed_only(cmd_sticker)))
    app.add_handler(CommandHandler("stickers", _allowed_only(cmd_stickers)))
    app.add_handler(CommandHandler("subs", _allowed_only(cmd_subs)))
    app.add_handler(CommandHandler("sub", _allowed_only(cmd_sub)))
    app.add_handler(CommandHandler("scan", _allowed_only(cmd_scan)))
    # Someone joining the group (or the bot itself being added). Not wrapped:
    # it needs to see a wrong-group add so it can decline politely.
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, on_new_members))
    # Joins reported only as a member-status change (join requests / approved
    # joins). Also does its own whitelist check, like on_new_members.
    app.add_handler(ChatMemberHandler(on_member_status, ChatMemberHandler.CHAT_MEMBER))
    # New posts in the subtitle channel (the bot is an admin there). Wrapped:
    # _chat_allowed explicitly allows SUBTITLE_CHAT_ID.
    app.add_handler(
        MessageHandler(filters.Document.ALL & filters.ChatType.CHANNEL, _allowed_only(on_channel_post))
    )
    # Old subtitle posts forwarded from the channel to the bot in PM (backfill,
    # no AI). Only documents can carry a subtitle post.
    app.add_handler(
        MessageHandler(filters.Document.ALL, _allowed_only(on_pm_media))
    )
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, _allowed_only(on_text))
    )
    app.add_error_handler(on_error)
    return app


# --------------------------------------------------------------------------
# Webhook mode (Render and other hosts)
# --------------------------------------------------------------------------
def webhook_secret() -> str:
    """
    The value Telegram signs every webhook request with.

    Derived from the bot token by default, so it is stable across restarts and
    needs no extra config, but is impossible to guess without the token.
    """
    if config.WEBHOOK_SECRET:
        return config.WEBHOOK_SECRET
    return hashlib.sha256(config.BOT_TOKEN.encode()).hexdigest()[:48]


def webhook_url() -> str:
    """Full public URL Telegram should POST to, or "" when we cannot know it."""
    base = config.WEBHOOK_URL
    if not base:
        return ""
    return f"{base}{config.WEBHOOK_PATH}"


def _status_blob() -> dict[str, object]:
    """Live numbers for GET /health. Cheap - no network calls."""
    return {
        "mode": config.BOT_MODE,
        "bot": config.BOT_NAME,
        "keys_ready": len(pool.available()),
        "keys_total": len(pool.keys),
        "used_today": pool.total_used_today(),
        "capacity": pool.capacity(),
        "messages": memory.total_messages(),
        "model": gemini.last_model_used or "-",
    }


async def _serve_webhook(app: Application) -> None:
    url = webhook_url()
    secret = webhook_secret()

    await app.initialize()
    await app.start()

    # Idempotent: safe on every boot, and it re-points the webhook if the
    # service URL changed.
    await app.bot.set_webhook(
        url=url,
        secret_token=secret or None,
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )
    log.info("webhook set -> %s", url)

    runner = web.AppRunner(
        webserver.build(
            app=app, path=config.WEBHOOK_PATH, secret=secret, status=_status_blob
        )
    )
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", config.PORT).start()
    log.info("listening on 0.0.0.0:%d (health at /health)", config.PORT)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, AttributeError, RuntimeError):
            # Windows has no add_signal_handler for these; Ctrl+C still works
            # because asyncio.run() cancels the main task.
            pass

    try:
        await stop.wait()
    finally:
        log.info("shutting down")
        await runner.cleanup()
        await app.stop()
        await app.shutdown()


def run_webhook() -> int:
    url = webhook_url()
    if not url:
        print(
            "\n  BOT_MODE=webhook but there is no public URL to register.\n"
            "  On Render this comes from RENDER_EXTERNAL_URL automatically.\n"
            "  Anywhere else, set WEBHOOK_URL=https://your-domain\n"
        )
        return 1

    print(
        f"""
  ============================================
    {config.BOT_NAME_SI}  ({config.BOT_NAME})  🌸
    {site_info.CREDIT_LINE}
  ============================================
    mode      : webhook
    url       : {url}
    port      : {config.PORT}
    chats     : {', '.join(str(c) for c in sorted(config.ALLOWED_CHAT_IDS)) or 'any chat'}
  ============================================
"""
    )

    app = build_app(webhook=True)
    try:
        asyncio.run(_serve_webhook(app))
    except KeyboardInterrupt:
        pass
    return 0


async def _webhook_info() -> None:
    """Print what Telegram currently has registered."""
    app = build_app(webhook=True)
    await app.initialize()
    try:
        info = await app.bot.get_webhook_info()
        print(f"  url             : {info.url or '(none - polling is fine)'}")
        print(f"  pending updates : {info.pending_update_count}")
        if info.last_error_message:
            print(f"  last error      : {info.last_error_message}")
    finally:
        await app.shutdown()


async def _clear_webhook() -> None:
    """Remove the webhook so long-polling works again on your PC."""
    app = build_app(webhook=True)
    await app.initialize()
    try:
        await app.bot.delete_webhook(drop_pending_updates=False)
        print("  webhook cleared - run.bat (polling) works again")
    finally:
        await app.shutdown()


def main() -> int:
    # Small maintenance flags, handy when switching between PC and Render.
    if "--webhook-info" in sys.argv:
        asyncio.run(_webhook_info())
        return 0
    if "--clear-webhook" in sys.argv:
        asyncio.run(_clear_webhook())
        return 0

    problems = config.validate()
    if problems:
        print("\n  Configuration problem(s):\n")
        for p in problems:
            print(f"   - {p}")
        print("\n  Fix them in the .env file next to bot.py, then run again.\n")
        return 1

    if config.BOT_MODE == "webhook":
        return run_webhook()

    print(
        f"""
  ============================================
    {config.BOT_NAME_SI}  ({config.BOT_NAME})  🌸
    {site_info.CREDIT_LINE}
  ============================================
    site      : {site_info.SITE_URL}
    channel   : {site_info.CHANNEL_URL}
    keys      : {len(config.API_KEYS)}
    models    : {', '.join(config.MODELS)}
    capacity  : ~{len(config.API_KEYS) * config.DAILY_LIMIT_PER_KEY} replies/day
    group mode: {config.GROUP_MODE}
    triggers  : {', '.join(config.TRIGGER_WORDS)}
    welcome   : {'on' if config.WELCOME_ENABLED else 'off'}
    stickers  : {'on - ' + config.STICKER_PACK if config.STICKERS_ENABLED else 'off'}
    chats     : {', '.join(str(c) for c in sorted(config.ALLOWED_CHAT_IDS)) or 'any chat'}
  ============================================
    Ctrl+C to stop
"""
    )

    app = build_app()
    app.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nbye 👋")
