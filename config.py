"""
Configuration for the Natsuki (නෙතුකි) Telegram bot.

Every setting can be overridden from the `.env` file sitting next to this file.
Nothing here talks to the network - it is pure settings loading.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

load_dotenv(BASE_DIR / ".env", override=False)


def _csv(name: str, default: str = "") -> list[str]:
    """Read a comma (or newline) separated list from the environment."""
    raw = os.getenv(name, default) or ""
    return [p.strip() for p in raw.replace("\n", ",").split(",") if p.strip()]


def _int(name: str, default: int) -> int:
    try:
        return int(float(str(os.getenv(name, default)).strip()))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(str(os.getenv(name, default)).strip())
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------
# Telegram
# --------------------------------------------------------------------------
BOT_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()

# Telegram user IDs allowed to run admin commands (/keys, /stats, /models).
ADMIN_IDS = {int(x) for x in _csv("ADMIN_USER_IDS") if x.lstrip("-").isdigit()}

# The only chats the bot will work in. Group ids are negative (-100...).
# Empty means "no restriction" - useful while you are still testing.
# Anyone can find a chat id with /id, which is never blocked.
ALLOWED_CHAT_IDS = {
    int(x) for x in _csv("ALLOWED_CHAT_IDS") if x.lstrip("-").isdigit()
}

# --------------------------------------------------------------------------
# Gemini
# --------------------------------------------------------------------------
# Add as many free-tier keys as you like: KEY1,KEY2,KEY3
API_KEYS = _csv("GEMINI_API_KEYS")

# Tried left to right. If one model 404s on every key we move to the next.
# gemini-3.5-flash-lite is the sweet spot: 15 RPM / 250K TPM / 500 req per day
# on the free tier, which is 25x the daily allowance of plain 3.x Flash.
# gemini-2.5-flash-lite is retired and answers 404 - do not put it back.
MODELS = _csv(
    "GEMINI_MODELS",
    "gemini-3.5-flash-lite,gemini-3.1-flash-lite,"
    "gemini-flash-lite-latest,gemini-3.5-flash",
)

# "off"    -> no thinking (fastest, cheapest)
# "low"    -> a little reasoning (good balance for chat)
# "default"-> let Google decide
THINKING = (os.getenv("GEMINI_THINKING") or "low").strip().lower()

TEMPERATURE = _float("GEMINI_TEMPERATURE", 0.95)
MAX_OUTPUT_TOKENS = _int("GEMINI_MAX_OUTPUT_TOKENS", 1024)
REQUEST_TIMEOUT = _float("GEMINI_TIMEOUT", 60.0)

# Stay a little under Google's real 500/day free limit so we degrade gracefully
# instead of slamming into hard 429s.
DAILY_LIMIT_PER_KEY = _int("DAILY_LIMIT_PER_KEY", 470)

# --------------------------------------------------------------------------
# Hosting (Render / any PaaS)
# --------------------------------------------------------------------------
# "polling" -> the bot dials out to Telegram. Works anywhere, needs no URL.
#              This is what run.bat uses on your PC.
# "webhook" -> Telegram posts updates to us. Required on Render's free tier,
#              because a free web service only wakes up for inbound traffic.
BOT_MODE = (os.getenv("BOT_MODE") or "polling").strip().lower()

# Port to bind in webhook mode. Render injects PORT (default 10000) and routes
# the public HTTPS URL to it.
PORT = _int("PORT", 10000)

# Did the platform hand us a port? Locally it is normally absent, which is how
# "auto" below tells "running on a PC" from "running on a host".
PORT_FROM_ENV = "PORT" in os.environ

# In polling mode, also open the HTTP health port.
# Many hosts (Render, Railway, Koyeb, Pella-style panels) treat "nothing is
# listening on $PORT" as a failed deploy and kill the container. A polling bot
# opens no port at all, so it looks dead even when it is working perfectly.
# "auto" = on when the platform gave us PORT, off when it did not, so a PC is
# never affected.
SERVE_HEALTH = (os.getenv("SERVE_HEALTH") or "auto").strip().lower()


def health_server_enabled() -> bool:
    if SERVE_HEALTH in {"0", "false", "no", "off"}:
        return False
    if SERVE_HEALTH in {"1", "true", "yes", "on"}:
        return True
    return PORT_FROM_ENV

# Public base URL Telegram should post to. On Render this is set for you as
# RENDER_EXTERNAL_URL, so you normally leave WEBHOOK_URL empty.
# Tried in order; the first non-empty one wins. Platforms that hand you a bare
# hostname (no scheme) are normalised to https:// below.
_URL_SOURCES = (
    "WEBHOOK_URL",
    "PUBLIC_URL",
    "RENDER_EXTERNAL_URL",
    "RAILWAY_PUBLIC_DOMAIN",
)


def _public_url() -> str:
    for name in _URL_SOURCES:
        raw = (os.getenv(name) or "").strip()
        if not raw:
            continue
        if "://" not in raw:
            raw = "https://" + raw
        return raw.rstrip("/")
    return ""


WEBHOOK_URL = _public_url()

# Path the webhook listens on. Kept unguessable-ish; the real protection is the
# secret token below.
WEBHOOK_PATH = (os.getenv("WEBHOOK_PATH") or "/telegram").strip()
if not WEBHOOK_PATH.startswith("/"):
    WEBHOOK_PATH = "/" + WEBHOOK_PATH

# Telegram signs every webhook request with this value. Empty means "derive a
# stable one from the bot token", which survives restarts with no extra config.
WEBHOOK_SECRET = (os.getenv("WEBHOOK_SECRET") or "").strip()

# --------------------------------------------------------------------------
# Branding / the website the bot helps with
# --------------------------------------------------------------------------
SITE_URL = (os.getenv("SITE_URL") or "https://anilanka.netlify.app").strip().rstrip("/")
CHANNEL_URL = (os.getenv("CHANNEL_URL") or "https://t.me/AniLankaMain").strip()
COMMUNITY = (os.getenv("COMMUNITY") or "AniLanka Community").strip()

# --------------------------------------------------------------------------
# Subtitle channel
# --------------------------------------------------------------------------
# Public channel where the completed-anime subtitles are posted (@AniLankaSub).
# The bot is an admin there, so it receives every new post; posts missed while
# the bot was down are picked up with /scan (or by forwarding them to the bot
# in PM). Set SUBTITLE_CHAT_ID=0 to disable the feature.
SUBTITLE_CHAT_ID = _int("SUBTITLE_CHAT_ID", -1005698953558)

# The channel's public username (without @), used for the "Channel post"
# button: t.me/<username>/<id> opens for everyone, while t.me/c/... links only
# open for channel members. Leave empty to use the private-channel form.
SUBTITLE_CHAT_USERNAME = (os.getenv("SUBTITLE_CHAT_USERNAME") or "AniLankaSub").strip().lstrip("@")

# --------------------------------------------------------------------------
# Behaviour
# --------------------------------------------------------------------------
BOT_NAME = (os.getenv("BOT_NAME") or "Natsuki").strip()
BOT_NAME_SI = (os.getenv("BOT_NAME_SI") or "නෙතුකි").strip()

# Bumped when behaviour changes, so /ping can tell you which copy is running.
# Useful when the same bot lives on a PC and a host and you are not sure which
# one answered.
BOT_VERSION = "1.19"

# Greet people who join a group.
WELCOME_ENABLED = (os.getenv("WELCOME_ENABLED") or "true").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}

# --------------------------------------------------------------------------
# Stickers
# --------------------------------------------------------------------------
STICKERS_ENABLED = (os.getenv("STICKERS_ENABLED") or "true").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}

# Pack short name from https://t.me/addstickers/<name>
STICKER_PACK = (os.getenv("STICKER_PACK") or "luckystarnicole").strip()

# Minimum seconds between *unprompted* stickers in one chat. An explicit
# "send a sticker" request always ignores this.
STICKER_COOLDOWN = _float("STICKER_COOLDOWN", 60.0)

# "mention" -> only answer when @mentioned / replied to / name called
# "always"  -> answer every message in groups (needs privacy mode disabled)
GROUP_MODE = (os.getenv("GROUP_MODE") or "mention").strip().lower()

# Names she always answers to, in both scripts.
#
# These are compiled in on purpose. TRIGGER_WORDS below is *added* to this list,
# never a replacement for it: an old .env or a stale panel variable must not be
# able to stop her answering to her own name. That exact drift is what made the
# hosted copy ignore "nethuki" while the local one worked.
CORE_TRIGGERS = ("natsuki", "nethuki", "nethukii", "නෙතුකි", "නට්සුකි")


def _dedupe(words: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for w in words:
        key = w.lower()
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


# Extra names you want her to answer to, case-insensitive. Purely additive -
# see CORE_TRIGGERS. A repeated final letter is handled in bot.py, so
# "nethukiii" matches without being listed anywhere.
TRIGGER_WORDS = _dedupe([*CORE_TRIGGERS, *_csv("TRIGGER_WORDS", "nethu")])

# How many past messages (user + bot) to keep as context per chat.
MAX_HISTORY_MESSAGES = _int("MAX_HISTORY_MESSAGES", 16)

# Anti-spam: seconds a single user must wait between requests.
USER_COOLDOWN = _float("USER_COOLDOWN", 6.0)
# Anti-flood: seconds between bot answers in one chat.
CHAT_COOLDOWN = _float("CHAT_COOLDOWN", 1.5)

# Telegram hard-caps messages at 4096 chars.
MAX_TELEGRAM_CHARS = 4000

DB_PATH = DATA_DIR / "natsuki.db"
LOG_PATH = DATA_DIR / "natsuki.log"


def validate() -> list[str]:
    """Return a list of human-readable problems, empty when we are good to go."""
    problems: list[str] = []
    if not BOT_TOKEN or ":" not in BOT_TOKEN:
        problems.append(
            "TELEGRAM_BOT_TOKEN is missing or malformed. Get it from @BotFather."
        )
    if not API_KEYS:
        problems.append(
            "GEMINI_API_KEYS is empty. Create a free key at https://aistudio.google.com/apikey"
        )
    if not MODELS:
        problems.append("GEMINI_MODELS is empty.")
    return problems


def mask(key: str) -> str:
    """Safe way to show a key in logs / chat: AIza...9f2c"""
    if len(key) <= 10:
        return key[:3] + "***"
    return f"{key[:6]}...{key[-4:]}"
