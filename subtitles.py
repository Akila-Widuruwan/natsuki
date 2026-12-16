"""
Find subtitle files posted in the private "Sinhala Subtitles Completed" channel.

The bot is an administrator in that channel, so Telegram delivers every new
channel post to it (channel_post updates) and we index each document into a
small SQLite table. The Bot API cannot read a channel's history, so posts the
bot missed while it was down are recovered in two ways:

  - /scan in PM: the bot walks the channel's message ids one by one, asks
    Telegram to forward each unseen post to the admin (the bot deletes it right
    away) and indexes whatever document comes back. A forward keeps the
    original channel id + message id, which is exactly what the "Channel post"
    link needs. A cursor in the meta table remembers how far the scan got.
  - forwarding old posts from the channel to the bot by hand (on_pm_media).

Flow (same two-pass idea as the catalogue lookup):
  - persona tells the model to emit  [[sub:Title | S1 | E3 | Sinhala]]
  - bot.py catches the tag, calls resolve() here (parse -> search the index)
  - the matching document(s) are re-sent by file_id, with a button linking to
    the original channel post; the model writes a short Sinhala caption.

No network calls here at all - everything is local to the bot.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from pathlib import Path
from typing import NamedTuple

import config

log = logging.getLogger(__name__)

# Telegram media groups hold at most 10 items; sending more would be a flood
# anyway. The rest stay one tap away behind the channel-post button.
MAX_FILES = 10

DB_PATH = config.DATA_DIR / "subtitles.db"

# --------------------------------------------------------------------------
# Parsing the [[sub:...]] tag
# --------------------------------------------------------------------------
class SubRequest(NamedTuple):
    title: str
    season: int | None
    episode: int | None
    lang: str | None      # "si" / "en" / None (any)


_LANG_ALIASES: dict[str, str] = {
    "si": "si", "sin": "si", "sinhala": "si", "sinhalese": "si",
    "සිංහල": "si", "සින්හල": "si",
    "en": "en", "eng": "en", "english": "en", "ඉංග්‍රීසි": "en", "english sub": "en",
}
_LANG_LABEL = {"si": "Sinhala", "en": "English"}
_LANG_WORDS = {
    "si": ("sinhala", "sinhalese", "සිංහල"),
    "en": ("english", "ඉංග්‍රීසි"),
}

_SEASON_FIELD = re.compile(r"^(?:s|season|සීසන්)\s*0?(\d{1,2})$", re.IGNORECASE)
_EP_FIELD = re.compile(r"^(?:e|ep|episode|ep\.?|episode no\.?)\s*0?(\d{1,3})$", re.IGNORECASE)
_NUM_FIELD = re.compile(r"^0?(\d{1,3})$")
_SXXEXX = re.compile(
    r"\bs(?:eason)?\s*0?(\d{1,2})\s*[.\-]?\s*e(?:p(?:isode)?)?\s*0?(\d{1,3})\b",
    re.IGNORECASE,
)
_SEASON_IN = re.compile(r"\bseason\s*0?(\d{1,2})\b", re.IGNORECASE)
_EP_IN = re.compile(r"\b(?:episode|ep\.?|e)\s*0?(\d{1,3})\b", re.IGNORECASE)
_LANG_WORD = re.compile(r"\b(sinhala|sinhalese|english)\b", re.IGNORECASE)

_PLACEHOLDERS = {"", "-", "—", "–", "none", "n/a", "na", "null"}


def _lang_code(value: str | None) -> str | None:
    if not value:
        return None
    key = str(value).strip().casefold()
    if key in _LANG_ALIASES:
        return _LANG_ALIASES[key]
    for word, code in _LANG_ALIASES.items():
        if word and word in key:
            return code
    return None


def _strip_markers(title: str) -> str:
    """Drop 'Season 2' / 'S01E03' / 'Episode 3' / language words from a title."""
    out = title
    out = _SXXEXX.sub(" ", out)
    out = _SEASON_IN.sub(" ", out)
    out = _EP_IN.sub(" ", out)
    out = _LANG_WORD.sub(" ", out)
    out = re.sub(r"\s{2,}", " ", out)
    return out.strip(" ,.-–—")


def parse_request(value: str) -> SubRequest:
    """
    Parse the tag body into title / season / episode / language.

    Canonical form written by the model:

        Title | S1 | E3 | Sinhala

    Every field is optional: "Solo Leveling | 3" (bare episode), "Solo Leveling
    S01E03 Sinhala", "Your Name | - | E1 | -" all work.
    """
    raw = " ".join((value or "").split())
    fields = [f.strip() for f in re.split(r"[|｜]", raw)]
    fields = [f for f in fields if f.casefold() not in _PLACEHOLDERS]
    if not fields:
        return SubRequest("", None, None, None)

    title = fields[0]
    season: int | None = None
    episode: int | None = None
    lang: str | None = None

    for field in fields[1:]:
        code = _lang_code(field)
        if code and not _SEASON_FIELD.match(field) and not _EP_FIELD.match(field):
            lang = lang or code
            continue
        m = _SEASON_FIELD.match(field)
        if m:
            season = season if season is not None else int(m.group(1))
            continue
        m = _EP_FIELD.match(field)
        if m:
            episode = episode if episode is not None else int(m.group(1))
            continue
        m = _NUM_FIELD.match(field)
        if m:
            # Bare number: the first one is the episode, a later one a season.
            if episode is None:
                episode = int(m.group(1))
            elif season is None:
                season = int(m.group(1))
            continue
        m = _SXXEXX.search(field)
        if m:
            season = season if season is not None else int(m.group(1))
            episode = episode if episode is not None else int(m.group(2))
            continue
        m = _SEASON_IN.search(field)
        if m and season is None:
            season = int(m.group(1))
        m = _EP_IN.search(field)
        if m and episode is None:
            episode = int(m.group(1))
        if lang is None:
            m = _LANG_WORD.search(field)
            if m:
                lang = _LANG_ALIASES.get(m.group(1).casefold())

    # The title field itself may carry the markers ("Solo Leveling S01E03").
    m = _SXXEXX.search(title)
    if m:
        season = season if season is not None else int(m.group(1))
        episode = episode if episode is not None else int(m.group(2))
    if season is None:
        m = _SEASON_IN.search(title)
        if m:
            season = int(m.group(1))
    if episode is None:
        m = _EP_IN.search(title)
        if m:
            episode = int(m.group(1))
    if lang is None:
        m = _LANG_WORD.search(raw)
        if m:
            lang = _LANG_ALIASES.get(m.group(1).casefold())

    clean = _strip_markers(title) or title
    return SubRequest(clean, season, episode, lang)


# --------------------------------------------------------------------------
# Spotting a subtitle request in a raw message (before any AI call)
# --------------------------------------------------------------------------
# The chat model sometimes forgets the [[sub:...]] tag and answers a subtitle
# request as a site question ("the site plays videos with subtitles, no
# separate files"). Any message that mentions subtitles is therefore routed
# straight to the index, without waiting for the tag.

# Latin keywords: ASCII, so \b is safe here ("Subaru" does not match "sub").
_HINT_LATIN = re.compile(r"\b(?:subtitles?|subs?|srt|vtt)\b", re.IGNORECASE)
# Sinhala combining marks make \b unusable, so plain substring search.
_HINT_SINHALA = ("උපසිරැසි", "උපසිරසි", "සබ්ටයිටල්", "සබ්ස්", "සබ්")


def looks_like_request(text: str) -> bool:
    """True when the message is asking for subtitle file(s)."""
    if not text:
        return False
    if _HINT_LATIN.search(text):
        return True
    return any(word in text for word in _HINT_SINHALA)


# Words that surround a subtitle request but are never part of a title.
_TITLE_STOP = {
    "subtitle", "subtitles", "sub", "subs", "srt", "vtt", "file", "files",
    "please", "pls", "plz", "can", "could", "would", "you", "u", "find",
    "give", "send", "share", "me", "for", "the", "a", "an", "of", "and",
    "i", "want", "need", "wanna", "have", "has", "do", "does", "is", "are",
    "there", "any", "this", "that", "it", "its", "my", "your", "we", "us",
    "anime", "show", "series", "movie", "film", "episode", "episodes", "ep",
    "eps", "season", "seasons", "english", "sinhala", "sinhalese",
    "ekak", "denna", "dennako", "one", "ona", "oni", "thiyenawada",
    "thiyenawda", "thiyenada", "thiyanawada", "thiyena", "mata", "man",
    "api", "ane", "ko", "karala", "hoyaganna", "hoyala", "balanna",
    "puluwanda", "puluwan", "da", "nadda", "wage", "with", "from", "get",
    "download", "link", "tika", "tikak", "podak", "poddak", "danna",
    "ewanna", "karanna", "completed", "complete", "full", "all", "batch",
    "zip", "available", "also", "too", "or", "not", "no", "where", "how",
    "what", "which", "mokada", "kohenda",
}
_TITLE_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9'&:;\-\.]*")
_NUM_ONLY = re.compile(r"^\d+$")
_MARKER_WORD = re.compile(r"^(?:s\d+e\d+|s\d+|e\d+|season\d*|ep\d*)$", re.IGNORECASE)


def extract_title(prompt: str) -> str:
    """
    Best-effort English title from a raw subtitle request, no AI involved.

    Anime titles are written in Latin script even inside Sinhala messages, so
    the Latin words that are not request filler / season-episode markers are
    the title: "මට Solo Leveling episode 3 subtitle ඕන" -> "Solo Leveling".
    Returns "" when nothing usable is left (e.g. the title was in Sinhala).
    """
    kept: list[str] = []
    for raw in _TITLE_TOKEN.findall(prompt or ""):
        token = raw.strip(".,!?:;-")
        if not token:
            continue
        low = token.casefold()
        if low in _TITLE_STOP or _NUM_ONLY.match(token) or _MARKER_WORD.match(token):
            continue
        kept.append(token)
    return " ".join(kept)


def build_value(title: str, prompt: str) -> str:
    """'Title | S2 | E5 | English' from a title and the raw request text."""
    season, episode = parse_markers(prompt)
    lang: str | None = None
    m = _LANG_WORD.search(prompt or "")
    if m:
        lang = _LANG_ALIASES.get(m.group(1).casefold())
    if lang is None:
        if "සිංහල" in (prompt or ""):
            lang = "si"
        elif "ඉංග්‍රීසි" in (prompt or "") or "ඉංග්රීසි" in (prompt or ""):
            lang = "en"
    parts = [
        " ".join((title or "").split()),
        f"S{season}" if season is not None else "-",
        f"E{episode}" if episode is not None else "-",
        _LANG_LABEL.get(lang, "-"),
    ]
    return " | ".join(parts)


# Dedicated prompt for turning a subtitle request into the [[sub:...]] tag.
# Short on purpose (no persona, no site facts): cheap input, one-line output.
CLASSIFY_PROMPT = """\
You extract subtitle search details from one Telegram message.

The message asks for anime subtitle file(s) (subs / උපසිරැසි). Do NOT answer it.
Reply with ONE line only, exactly this format:

[[sub:Title | S<season> | E<episode> | <language>]]

Rules:
- Title: the anime title in English (romaji), nothing else. If the title is
  written in Sinhala, give its English name.
- Season: "S1" .. "S12" if a season is named, else "-".
- Episode: "E1" .. "E1999" if an episode number is named, else "-".
- Language: "Sinhala" or "English" if named, else "-".
- No other text, no explanation, no quotes.

Examples:
message: Solo Leveling episode 3 subtitle ekak denna
[[sub:Solo Leveling | - | E3 | -]]

message: මට Demon Slayer එකේ උපසිරැසි ඕන
[[sub:Demon Slayer | - | - | -]]

message: jujutsu kaisen s2 ep5 english subs thiyenawada
[[sub:Jujutsu Kaisen | S2 | E5 | English]]
"""


# --------------------------------------------------------------------------
# Normalising text + reading season/episode markers
# --------------------------------------------------------------------------
def _norm(text: str) -> str:
    """Lowercase, separators to spaces, keep letters/digits (incl. Sinhala)."""
    text = (text or "").lower()
    text = re.sub(r"[^\w]+", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def _compact(text: str) -> str:
    return re.sub(r"[^0-9a-z\u0d80-\u0dff]+", "", (text or "").lower())


# Used on already-normalised text ("solo leveling s01e03 1080p").
_MARK_SXXEXX = re.compile(r"\bs\s*0?(\d{1,2})\s*[._\-]?\s*e\s*0?(\d{1,3})\b", re.IGNORECASE)
_MARK_SEASON = re.compile(r"\b(?:season|s)\s*0?(\d{1,2})\b", re.IGNORECASE)
_MARK_EP = re.compile(r"\b(?:episode|ep|e)\s*0?(\d{1,3})\b", re.IGNORECASE)


def parse_markers(text: str) -> tuple[int | None, int | None]:
    """(season, episode) found in a caption or filename, or (None, None)."""
    t = _norm(text)
    season: int | None = None
    episode: int | None = None
    m = _MARK_SXXEXX.search(t)
    if m:
        season = int(m.group(1))
        episode = int(m.group(2))
    if season is None:
        m = _MARK_SEASON.search(t)
        if m:
            season = int(m.group(1))
    if episode is None:
        m = _MARK_EP.search(t)
        if m:
            episode = int(m.group(1))
    return season, episode


# --------------------------------------------------------------------------
# Index storage (SQLite)
# --------------------------------------------------------------------------
_SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    chat_id    INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    album_id   TEXT    NOT NULL,
    file_id    TEXT    NOT NULL,
    file_name  TEXT    NOT NULL DEFAULT '',
    mime_type  TEXT    NOT NULL DEFAULT '',
    file_size  INTEGER NOT NULL DEFAULT 0,
    caption    TEXT    NOT NULL DEFAULT '',
    post_date  INTEGER NOT NULL DEFAULT 0,
    indexed_at INTEGER NOT NULL DEFAULT (strftime('%s','now')),
    PRIMARY KEY (chat_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_posts_album ON posts(chat_id, album_id);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None


def _db() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
        _conn.executescript(_SCHEMA)
        _conn.commit()
    return _conn


def close() -> None:
    """Close the connection (used by tests when pointing DB_PATH somewhere else)."""
    global _conn
    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None


def configured() -> bool:
    return bool(config.SUBTITLE_CHAT_ID)


def post_link(message_id: int, chat_id: int | None = None) -> str:
    """
    Link to the original channel post.

    Public channels get the t.me/<username>/<id> form - it opens for everyone,
    members or not. Without a username we fall back to the private-channel
    form t.me/c/<internal id>/<message id>, which only opens for members.
    """
    chat = int(chat_id if chat_id is not None else config.SUBTITLE_CHAT_ID)
    username = (config.SUBTITLE_CHAT_USERNAME or "").strip().lstrip("@")
    if username and chat == int(config.SUBTITLE_CHAT_ID):
        return f"https://t.me/{username}/{int(message_id)}"
    internal = str(abs(chat))
    if internal.startswith("100") and len(internal) > 10:
        internal = internal[3:]
    return f"https://t.me/c/{internal}/{int(message_id)}"


def index_post(
    *,
    message_id: int,
    file_id: str,
    file_name: str = "",
    mime_type: str = "",
    file_size: int = 0,
    caption: str = "",
    date: int = 0,
    album_id: str | None = None,
    chat_id: int | None = None,
) -> bool:
    """
    Add (or refresh) one document from the subtitle channel.

    Album posts often carry the caption on only one of their items, so the
    caption is copied to every row sharing the album_id.
    """
    if not file_id or not message_id:
        return False
    chat = int(chat_id if chat_id is not None else config.SUBTITLE_CHAT_ID)
    album = str(album_id or f"m{int(message_id)}")
    caption = (caption or "").strip()
    with _lock:
        db = _db()
        if caption:
            db.execute(
                "UPDATE posts SET caption=? WHERE chat_id=? AND album_id=? AND caption<>?",
                (caption, chat, album, caption),
            )
        else:
            row = db.execute(
                "SELECT caption FROM posts WHERE chat_id=? AND album_id=? AND caption<>'' "
                "LIMIT 1",
                (chat, album),
            ).fetchone()
            if row:
                caption = row[0]
        db.execute(
            "INSERT INTO posts (chat_id, message_id, album_id, file_id, file_name, mime_type,"
            " file_size, caption, post_date) VALUES (?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(chat_id, message_id) DO UPDATE SET"
            " album_id=excluded.album_id, file_id=excluded.file_id,"
            " file_name=excluded.file_name, mime_type=excluded.mime_type,"
            " file_size=excluded.file_size,"
            " caption=CASE WHEN excluded.caption<>'' THEN excluded.caption ELSE posts.caption END,"
            " post_date=CASE WHEN excluded.post_date<>0 THEN excluded.post_date ELSE posts.post_date END",
            (
                chat, int(message_id), album, file_id, file_name or "", mime_type or "",
                int(file_size or 0), caption, int(date or 0),
            ),
        )
        db.commit()
    return True


def clear(chat_id: int | None = None) -> int:
    """Empty the index (tests, or a deliberate reset)."""
    chat = int(chat_id if chat_id is not None else config.SUBTITLE_CHAT_ID)
    with _lock:
        db = _db()
        cur = db.execute("DELETE FROM posts WHERE chat_id=?", (chat,))
        db.execute("DELETE FROM meta WHERE key=?", (_cursor_key(chat),))
        db.commit()
    return cur.rowcount


def message_ids(chat_id: int | None = None) -> set[int]:
    """Every channel message id currently in the index."""
    chat = int(chat_id if chat_id is not None else config.SUBTITLE_CHAT_ID)
    with _lock:
        rows = _db().execute(
            "SELECT message_id FROM posts WHERE chat_id=?", (chat,)
        ).fetchall()
    return {int(r[0]) for r in rows}


def _cursor_key(chat: int) -> str:
    return f"cursor:{chat}"


def get_cursor(chat_id: int | None = None) -> int:
    """
    Highest channel message id a /scan has already walked past (0 = never).

    Kept separately from the index because a channel also holds text posts and
    service messages: those are not indexed, but the scan should not re-probe
    them every time.
    """
    chat = int(chat_id if chat_id is not None else config.SUBTITLE_CHAT_ID)
    with _lock:
        row = _db().execute(
            "SELECT value FROM meta WHERE key=?", (_cursor_key(chat),)
        ).fetchone()
    try:
        return int(row[0]) if row else 0
    except (TypeError, ValueError):
        return 0


def set_cursor(value: int, chat_id: int | None = None) -> None:
    chat = int(chat_id if chat_id is not None else config.SUBTITLE_CHAT_ID)
    with _lock:
        db = _db()
        db.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (_cursor_key(chat), str(int(value))),
        )
        db.commit()


def stats(chat_id: int | None = None) -> dict:
    chat = int(chat_id if chat_id is not None else config.SUBTITLE_CHAT_ID)
    with _lock:
        db = _db()
        count = db.execute("SELECT COUNT(*) FROM posts WHERE chat_id=?", (chat,)).fetchone()[0]
        albums = db.execute(
            "SELECT COUNT(DISTINCT album_id) FROM posts WHERE chat_id=?", (chat,)
        ).fetchone()[0]
        last = db.execute(
            "SELECT MAX(indexed_at) FROM posts WHERE chat_id=?", (chat,)
        ).fetchone()[0] or 0
        rows = db.execute(
            "SELECT caption, file_name FROM posts WHERE chat_id=? "
            "ORDER BY indexed_at DESC, message_id DESC LIMIT 5",
            (chat,),
        ).fetchall()
    return {
        "count": count,
        "albums": albums,
        "last": last,
        "samples": [r[0] or r[1] for r in rows],
    }


# --------------------------------------------------------------------------
# Search
# --------------------------------------------------------------------------
_STOP = {"the", "a", "an", "of", "and", "to", "in", "for", "with"}
_NOISE = {
    "season", "seasons", "episode", "episodes", "ep", "eps", "sub", "subs",
    "subtitle", "subtitles", "sinhala", "sinhalese", "english", "full",
    "complete", "completed", "batch", "pack", "all", "e", "s",
}
MIN_TITLE_RATIO = 0.6


def _title_tokens(title: str) -> list[str]:
    return [t for t in _norm(title).split() if t not in _NOISE and t not in _STOP]


def _title_ratio(title: str, album: dict) -> float:
    tokens = _title_tokens(title)
    if not tokens:
        return 0.0
    compact_title = "".join(tokens)
    if compact_title and compact_title in album["compact"]:
        return 1.0
    words = set(album["text"].split())
    present = sum(1 for t in tokens if t in words)
    return present / len(tokens)


def _album_list(chat_id: int) -> list[dict]:
    with _lock:
        rows = _db().execute(
            "SELECT message_id, album_id, file_id, file_name, caption, post_date "
            "FROM posts WHERE chat_id=? ORDER BY message_id ASC",
            (chat_id,),
        ).fetchall()

    albums: dict[str, dict] = {}
    for message_id, album_id, file_id, file_name, caption, post_date in rows:
        a = albums.get(album_id)
        if a is None:
            a = {
                "album_id": album_id,
                "message_id": int(message_id),
                "caption": "",
                "post_date": int(post_date or 0),
                "files": [],
                "seasons": set(),
                "episodes": set(),
                "texts": [],
            }
            albums[album_id] = a
        a["message_id"] = min(a["message_id"], int(message_id))
        a["post_date"] = max(a["post_date"], int(post_date or 0))
        if caption and len(caption) > len(a["caption"]):
            a["caption"] = caption
        f_s, f_e = parse_markers(file_name or "")
        if f_s is not None:
            a["seasons"].add(f_s)
        if f_e is not None:
            a["episodes"].add(f_e)
        a["files"].append({
            "message_id": int(message_id),
            "file_id": file_id,
            "file_name": file_name or "",
            "season": f_s,
            "episode": f_e,
        })
        a["texts"].append(_norm(f"{caption or ''} {file_name or ''}"))

    out: list[dict] = []
    for a in albums.values():
        a["text"] = " ".join(t for t in a["texts"] if t)
        a["compact"] = _compact(a["text"])
        # Captions often carry the season ("Season 2") even when filenames do
        # not. Episode markers from a caption are only a fallback: a batch
        # caption like "Episodes 1-12" must not hide the individual files.
        c_s, c_e = parse_markers(a["caption"])
        if c_s is not None:
            a["seasons"].add(c_s)
        if not a["episodes"] and c_e is not None:
            a["episodes"].add(c_e)
        out.append(a)
    return out


def _is_batch(album: dict) -> bool:
    return len(album["files"]) > 1 or not album["episodes"]


def _candidates(req: SubRequest, albums: list[dict], require_batch: bool = False):
    out: list[tuple[float, dict]] = []
    for a in albums:
        ratio = _title_ratio(req.title, a)
        if ratio < MIN_TITLE_RATIO:
            continue
        seasons = a["seasons"]
        episodes = a["episodes"]
        if req.season is not None and seasons and req.season not in seasons:
            continue
        if req.episode is not None and episodes and req.episode not in episodes:
            continue
        if require_batch and not _is_batch(a):
            continue

        score = ratio * 100.0
        if req.season is not None and req.season in seasons:
            score += 30.0
        if req.episode is not None:
            if req.episode in episodes:
                score += 50.0
            elif not episodes:
                score += 10.0
        if req.lang:
            words = _LANG_WORDS.get(req.lang, ())
            if any(w in a["text"] for w in words):
                score += 15.0
        out.append((score, a))
    out.sort(key=lambda item: (item[0], item[1]["post_date"]), reverse=True)
    return out


def _pick_files(album: dict, req: SubRequest) -> list[dict]:
    """Which files of the matched album to send for this request."""
    files = album["files"]
    if req.episode is None:
        return list(files)
    exact = [f for f in files if f["episode"] == req.episode]
    if exact:
        if req.season is not None:
            exact_s = [f for f in exact if f["season"] in (None, req.season)]
            if exact_s:
                return exact_s
        return exact
    # No per-file markers at all: it is a batch (zip / complete pack).
    if all(f["episode"] is None for f in files):
        return list(files)
    return []


def resolve(value: str) -> dict:
    """
    Parse the tag and search the index. Never raises, never touches the network.

    reason: ok | disabled | empty_index | no_episode | not_found
    """
    req = parse_request(value)
    out: dict = {
        "req": req,
        "reason": "ok",
        "album": None,
        "files": [],
        "link": "",
        "total": 0,
        "score": 0.0,
    }
    if not configured():
        out["reason"] = "disabled"
        return out

    chat = int(config.SUBTITLE_CHAT_ID)
    albums = _album_list(chat)
    out["total"] = len(albums)
    if not albums:
        out["reason"] = "empty_index"
        return out
    if not req.title:
        out["reason"] = "no_title"
        return out

    if req.episode is None:
        ranked = _candidates(req, albums, require_batch=True)
        if not ranked:
            out["reason"] = "no_episode"
            return out
    else:
        ranked = _candidates(req, albums)
        if not ranked:
            out["reason"] = "not_found"
            return out

    score, album = ranked[0]
    files = _pick_files(album, req)
    if not files:
        out["reason"] = "not_found"
        return out

    out["album"] = album
    out["files"] = files[:MAX_FILES]
    out["link"] = post_link(out["files"][0]["message_id"], chat)
    out["score"] = score
    return out


# --------------------------------------------------------------------------
# Text for the model + built-in Sinhala answers + buttons
# --------------------------------------------------------------------------
def _ep_num(episode: int | None) -> str:
    return str(int(episode)) if episode is not None else "-"


def prompt_block(result: dict) -> str:
    """The second-pass prompt addition. English for precision; reply in Sinhala."""
    req: SubRequest = result["req"]
    ep = _ep_num(req.episode)
    reason = result["reason"]

    lines = ["", "=== SUBTITLE LOOKUP RESULT (live, just now) ==="]
    lines.append(
        f'Request: "{req.title}" | season={req.season or "-"} | episode={ep} | '
        f'language={_LANG_LABEL.get(req.lang or "", "any")}'
    )

    if reason == "disabled":
        lines.append("Subtitle search is not configured on this bot.")
        lines.append("Tell the user you cannot look for subtitles right now.")
    elif reason == "empty_index":
        lines.append("The subtitle channel index is empty - no posts have been indexed yet.")
        lines.append(
            "Tell the user you have not got the subtitles indexed yet; the admins are "
            "still adding them. Do NOT pretend to have found a file."
        )
    elif reason == "no_episode":
        lines.append("No episode number was given and no complete-pack post was found.")
        lines.append(
            "Ask the user which episode they want the subtitles for (episode number). "
            "If they want all episodes / a batch, say they can ask for the full pack. "
            "Do not guess an episode."
        )
    elif reason == "no_title":
        lines.append("No anime title was given in the request.")
        lines.append(
            "Ask the user which anime they want the subtitle for (the English title). "
            "Do not guess an anime."
        )
    elif reason == "not_found":
        lines.append(
            f'NOT FOUND in the subtitle channel: no post matches "{req.title}" '
            f'(season {req.season or "-"}, episode {ep}).'
        )
        lines.append(
            "Tell the user you could not find that subtitle in the channel right now. "
            "Do not invent a file or promise one."
        )
    else:
        album = result["album"]
        files = result.get("files") or []
        names = ", ".join(f["file_name"] or "subtitle file" for f in files[:4])
        if len(files) > 4:
            names += f", +{len(files) - 4} more"
        lines.append(f'FOUND in the subtitle channel: "{album["caption"] or names}"')
        lines.append(f"{len(files)} subtitle file(s) are ATTACHED to your reply: {names}")
        if len(files) == 1 and req.episode is not None:
            lines.append(f"Episode: {ep}")
        elif len(files) > 1:
            lines.append("All of these files are attached together in one reply.")
        lines.append(
            "Write a SHORT caption in Sinhala (one or two sentences) saying the subtitle "
            "file(s) are attached, naming the anime and the episode (or that it is the "
            "full pack). A channel-post button is attached - do NOT paste any URL."
        )

    lines.append("The lookup is already done - do NOT write another [[...]] tag.")
    lines.append("Answer in Sinhala, in character, short and cute.")
    return "\n".join(lines)


def fallback_caption(result: dict) -> str:
    """Built-in Sinhala caption, used when the model returns nothing/cut off."""
    req: SubRequest = result["req"]
    title = req.title or "ඒ anime"
    ep = _ep_num(req.episode)
    reason = result["reason"]

    if reason == "disabled":
        return "අනේ subtitle හොයන එක දැන් වැඩ කරන්නේ නැහැ 😅 admin ලාට කියන්න."
    if reason == "empty_index":
        return "අනේ subtitle ටික තාම මගේ index එකට ආවේ නැහැ 😅 ටිකකින් ආයේ ඇහුවද?"
    if reason == "no_episode":
        return (
            "මොන episode එකේ subtitle එකද ඕන? episode number එක කියන්න හොඳේ 🌸 "
            "(ඔක්කොම එකම pack එකක් ඕන නම් ඒකත් කියන්න)"
        )
    if reason == "no_title":
        return "මොන anime එකේ subtitle එකද ඕන? anime එකේ නම කියන්න හොඳේ 🌸"
    if reason == "not_found":
        if req.episode is not None:
            return (
                f"අනේ {title} episode {ep} එකේ subtitle එක නම් හොයාගන්න බැරි වුණා 😅 "
                "තාම channel එකට දාලා නැති වෙන්න පුළුවන්."
            )
        return (
            f"අනේ {title} එකේ subtitle එක නම් හොයාගන්න බැරි වුණා 😅 "
            "තාම channel එකට දාලා නැති වෙන්න පුළුවන්."
        )

    files = result.get("files") or []
    if len(files) > 1:
        return f"අන්න {title} එකේ subtitle files ටික 🌸"
    if req.episode is not None:
        return f"අන්න {title} episode {ep} එකේ subtitle file එක 🌸"
    return f"අන්න {title} එකේ subtitle file එක 🌸"


def command_caption(result: dict) -> str:
    """
    Short Sinhala caption for the /sub command (no AI involved).

    Same honesty as fallback_caption(), plus a usage hint when no anime was
    named and a clearer wording when a batch pack answers an episode request.
    """
    req: SubRequest = result["req"]
    title = req.title or "ඒ anime"
    ep = _ep_num(req.episode)
    reason = result["reason"]

    if reason == "no_title":
        return (
            "මොන anime එකේ subtitle එකද ඕන? මෙහෙම ලියන්න 🌸\n"
            "/sub Solo Leveling episode 3\n"
            "/sub Jujutsu Kaisen S2 E5 English"
        )
    if reason != "ok":
        return fallback_caption(result)

    files = result.get("files") or []
    if len(files) > 1:
        return f"අන්න {title} එකේ subtitle files {len(files)} ක් 🌸"
    first = files[0] if files else {}
    if req.episode is not None and first.get("episode") is None:
        # A batch zip / complete pack answered an episode request.
        return f"අන්න {title} එකේ complete pack එක 🌸 (episode {ep} එකත් ඒකේ ඇතුළේ)"
    if req.episode is not None:
        return f"අන්න {title} episode {ep} එකේ subtitle file එක 🌸"
    return f"අන්න {title} එකේ subtitle file එක 🌸"


def buttons_for(result: dict) -> list[list[tuple[str, str]]]:
    """Inline button back to the original channel post."""
    if result["reason"] == "ok" and result.get("link"):
        return [[("📢 Channel post", result["link"])]]
    return []
