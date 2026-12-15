"""
PM-only subtitle renamer - no AI, no Gemini quota.

An admin sends a subtitle document to the bot in private chat, then replies
with /rename New Name (or sends the file with that caption). The bot downloads
the file, re-uploads it under the new name, applies the saved prefix and, if
one is set, attaches the saved thumbnail.

Everything here is local and deterministic:
  - files over 10 MB are refused before anything is downloaded
  - only subtitle extensions are accepted
  - the prefix lives in data/renamer.json
  - the thumbnail lives in data/thumb.jpg (JPEG, <= 200 KB, <= 320 px)
"""

from __future__ import annotations

import io
import json
import os
import re
import threading
from pathlib import Path

import config

# Telegram's download limit for bots is 20 MB; subtitles are tiny anyway.
MAX_BYTES = 10 * 1024 * 1024

# Telegram's hard limits for sendDocument(thumbnail=...).
MAX_THUMB_BYTES = 200 * 1024
MAX_THUMB_SIDE = 320

MAX_NAME_LEN = 120
MAX_PREFIX_LEN = 60
MAX_FILENAME_BYTES = 200

# Subtitle / caption formats we agree to rename. .txt is included because a
# lot of old subtitle packs use it for the same thing.
SUBTITLE_EXTS = {
    ".srt", ".vtt", ".ass", ".ssa", ".sub", ".idx",
    ".sbv", ".lrc", ".ttml", ".dfxp", ".txt",
}

# Zipped subtitle packs are renamed just as often as bare files.
ARCHIVE_EXTS = {".zip", ".rar", ".7z"}

# Everything /rename accepts.
ALLOWED_EXTS = SUBTITLE_EXTS | ARCHIVE_EXTS

SETTINGS_PATH = config.DATA_DIR / "renamer.json"
THUMB_PATH = config.DATA_DIR / "thumb.jpg"

_BAD_CHARS = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]+')
_SPACES = re.compile(r"\s+")

_lock = threading.Lock()


# --------------------------------------------------------------------------
# Names
# --------------------------------------------------------------------------
def clean_name(text: str) -> str:
    """Make a single filename component safe: no path separators or junk."""
    text = _BAD_CHARS.sub(" ", text or "")
    text = _SPACES.sub(" ", text).strip()
    text = text.strip(". ")
    return text[:MAX_NAME_LEN].strip()


def clean_prefix(text: str) -> str:
    text = _BAD_CHARS.sub(" ", text or "")
    text = _SPACES.sub(" ", text).strip()
    text = text.strip(" .")
    return text[:MAX_PREFIX_LEN].strip()


def apply_prefix(name: str, prefix: str) -> str:
    """Put the prefix in front, without doubling it or glueing words together."""
    prefix = clean_prefix(prefix)
    if not prefix:
        return name
    if name.lower().startswith(prefix.lower()):
        return name
    sep = "" if prefix[-1] in "_-." else " "
    return f"{prefix}{sep}{name}"


def is_subtitle(filename: str | None) -> bool:
    return Path(filename or "").suffix.lower() in SUBTITLE_EXTS


def is_allowed(filename: str | None) -> bool:
    """Subtitle files and zipped subtitle packs are both accepted by /rename."""
    return Path(filename or "").suffix.lower() in ALLOWED_EXTS


def _limit_bytes(name: str, limit: int, ext: str) -> str:
    """Keep the whole filename inside Telegram's byte budget (Sinhala is 3 bytes/char)."""
    if len(name.encode("utf-8")) <= limit:
        return name
    stem = name[: -len(ext)] if ext and name.lower().endswith(ext.lower()) else name
    out = stem
    while out and len((out + ext).encode("utf-8")) > limit:
        out = out[:-1]
    return (out.rstrip() or "subtitle") + ext


def build_filename(new_name: str, original_name: str, prefix: str = "") -> str:
    """
    Final filename for /rename.

    The original extension is kept unless the admin typed a subtitle extension
    themselves. The prefix is applied last so "AniLanka" + "Solo Leveling
    S01E01" becomes "AniLanka Solo Leveling S01E01.srt".
    """
    original_ext = Path(original_name or "").suffix.lower()
    cleaned = clean_name(new_name)
    stem, typed_ext = os.path.splitext(cleaned)
    if typed_ext.lower() in ALLOWED_EXTS:
        base = clean_name(stem)
        final_ext = typed_ext.lower()
    else:
        base = cleaned
        final_ext = original_ext
    if not base:
        base = "subtitle"
    full = f"{apply_prefix(base, prefix)}{final_ext}"
    return _limit_bytes(full, MAX_FILENAME_BYTES, final_ext)


# --------------------------------------------------------------------------
# Saved settings (prefix + thumbnail)
# --------------------------------------------------------------------------
def _load() -> dict:
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save(data: dict) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_name(SETTINGS_PATH.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, SETTINGS_PATH)


def get_prefix() -> str:
    with _lock:
        return str(_load().get("prefix") or "")


def set_prefix(prefix: str) -> str:
    cleaned = clean_prefix(prefix)
    with _lock:
        data = _load()
        data["prefix"] = cleaned
        _save(data)
    return cleaned


def del_prefix() -> str:
    """Remove the prefix, returning whatever was there before."""
    with _lock:
        data = _load()
        old = str(data.pop("prefix", "") or "")
        _save(data)
    return old


def get_thumb() -> bytes | None:
    try:
        data = THUMB_PATH.read_bytes()
    except OSError:
        return None
    return data or None


def has_thumb() -> bool:
    return get_thumb() is not None


def process_thumb(data: bytes) -> tuple[bytes | None, str]:
    """
    Turn any image into a Telegram-legal document thumbnail.

    Returns (jpeg_bytes, "") on success or (None, reason). Pillow does the
    resizing when it is installed; without it we only accept a JPEG that is
    already inside Telegram's limits.
    """
    if not data:
        return None, "the image was empty"
    try:
        from PIL import Image
    except Exception:
        Image = None  # type: ignore[assignment]

    if Image is not None:
        try:
            img = Image.open(io.BytesIO(data))
            img.load()
            if img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGBA")
                bg = Image.new("RGB", img.size, (255, 255, 255))
                bg.paste(img, mask=img.split()[-1])
                img = bg
            else:
                img = img.convert("RGB")
            img.thumbnail((MAX_THUMB_SIDE, MAX_THUMB_SIDE))
            for quality in (85, 75, 65, 55, 45, 35, 25):
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=quality, optimize=True)
                out = buf.getvalue()
                if len(out) <= MAX_THUMB_BYTES:
                    return out, ""
            return None, "the image is still over 200 KB after compression"
        except Exception:
            return None, "that file could not be read as an image"

    if not data.startswith(b"\xff\xd8"):
        return None, "thumbnail must be a JPEG (install Pillow to convert others)"
    if len(data) > MAX_THUMB_BYTES:
        return None, "thumbnail must be under 200 KB"
    return data, ""


def set_thumb(data: bytes) -> tuple[bytes | None, str]:
    processed, err = process_thumb(data)
    if processed is None:
        return None, err
    THUMB_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = THUMB_PATH.with_name(THUMB_PATH.name + ".tmp")
    tmp.write_bytes(processed)
    os.replace(tmp, THUMB_PATH)
    return processed, ""


def del_thumb() -> bool:
    try:
        THUMB_PATH.unlink()
        return True
    except FileNotFoundError:
        return False
