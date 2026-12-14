"""
Send a real subtitle file to Telegram on request.

The site keeps each episode's subtitle tracks in Supabase:

    episodes.subtitles = [{url, label, lang, default?, filename?}, ...]

and the files themselves live in the public `subtitles` storage bucket (plus a
few older tracks on GitHub Pages). Both are publicly readable, so the bot can
fetch them with the site's public anon key - no admin or service-role key is
ever involved.

Flow, like the catalogue lookup: the model cannot reach the site, so the
persona tells it to emit `[[sub:Title | S1 | E3 | Sinhala]]`. bot.py catches
that tag, calls resolve() here (parse -> find anime -> find episode -> pick
track -> download bytes), and gives her a second pass with the real result so
she can write a short Sinhala caption. The file is attached to that reply as a
Telegram document.
"""

from __future__ import annotations

import logging
import re
import time
from typing import NamedTuple
from urllib.parse import unquote, urlparse

import httpx

import catalog
import config

log = logging.getLogger(__name__)

REQUEST_TIMEOUT = 8.0
DOWNLOAD_TIMEOUT = 20.0
# Telegram's bot upload limit is 50 MB; a subtitle that large is not a subtitle.
MAX_BYTES = 10 * 1024 * 1024

# Episodes change rarely; a short cache keeps repeated asks off the API.
CACHE_TTL = 180.0
FAIL_TTL = 20.0
CACHE_MAX = 100

# anime_id -> (expires_at, rows or None on failure)
_CACHE: dict[int, tuple[float, list[dict] | None]] = {}


# --------------------------------------------------------------------------
# Parsing the [[sub:...]] tag
# --------------------------------------------------------------------------
class SubRequest(NamedTuple):
    title: str
    season: int | None
    episode: float | None
    lang: str | None      # "si" / "en" / None (any)

    def search_title(self) -> str:
        """What to hand to catalog.lookup() - the title, with the season."""
        if self.season:
            return f"{self.title} Season {self.season}"
        return self.title


_LANG_ALIASES: dict[str, str] = {
    "si": "si", "sin": "si", "sinhala": "si", "sinhalese": "si",
    "සිංහල": "si", "සින්හල": "si",
    "en": "en", "eng": "en", "english": "en", "ඉංග්‍රීසි": "en", "english sub": "en",
}
_LANG_LABEL = {"si": "Sinhala", "en": "English"}

_SEASON_FIELD = re.compile(r"^(?:s|season|සීසන්)\s*0?(\d{1,2})$", re.IGNORECASE)
_EP_FIELD = re.compile(r"^(?:e|ep|episode|ep\.?|episode no\.?)\s*0?(\d{1,3}(?:\.\d)?)$", re.IGNORECASE)
_NUM_FIELD = re.compile(r"^0?(\d{1,3}(?:\.\d)?)$")
_SXXEXX = re.compile(r"\bs(?:eason)?\s*0?(\d{1,2})\s*[.\-]?\s*e(?:p(?:isode)?)?\s*0?(\d{1,3}(?:\.\d)?)\b", re.IGNORECASE)
_SEASON_IN = re.compile(r"\bseason\s*0?(\d{1,2})\b", re.IGNORECASE)
# The site is not consistent: "Season 02", "Season 2" and "S01" all appear in
# titles, so the season has to be readable from any of them.
_SEASON_TITLE = re.compile(
    r"(?:\bseason\s*0?(\d{1,2})\b|\bs0?(\d{1,2})\b)", re.IGNORECASE
)


def title_season(title: str) -> int | None:
    """Season number embedded in an anime title, or None."""
    m = _SEASON_TITLE.search(title or "")
    if not m:
        return None
    return int(m.group(1) or m.group(2))


def _pick_other(others: list[dict], season: int | None) -> dict | None:
    """
    Choose among the 'related matches' when the season query itself had no
    exact hit. This is the "Solo Leveling Season 1" vs "Solo Leveling S01"
    case - the season exists, the site just names it differently.
    """
    if not others:
        return None
    if season is None:
        return others[0]
    for other in others:
        if title_season(other.get("title") or "") == season:
            return other
    if season == 1:
        # A single-season title carries no marker at all; asking for S1 of it
        # means that title.
        for other in others:
            if title_season(other.get("title") or "") is None:
                return other
    return None
_EP_IN = re.compile(r"\b(?:episode|ep\.?|e)\s*0?(\d{1,3}(?:\.\d)?)\b", re.IGNORECASE)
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

    but every field is optional except the title and the episode, and a bare
    "Solo Leveling | 3" or "Solo Leveling S01E03 Sinhala" also works.
    """
    raw = " ".join((value or "").split())
    fields = [f.strip() for f in re.split(r"[|｜]", raw)]
    fields = [f for f in fields if f.casefold() not in _PLACEHOLDERS]
    if not fields:
        return SubRequest("", None, None, None)

    title = fields[0]
    season: int | None = None
    episode: float | None = None
    lang: str | None = None

    for field in fields[1:]:
        code = _lang_code(field)
        if code and not _SEASON_FIELD.match(field) and not _EP_FIELD.match(field):
            lang = lang or code
            continue
        m = _SEASON_FIELD.match(field)
        if m:
            season = season or int(m.group(1))
            continue
        m = _EP_FIELD.match(field)
        if m:
            episode = episode or float(m.group(1))
            continue
        m = _NUM_FIELD.match(field)
        if m:
            # Bare number: the first one is the episode, a later one a season.
            if episode is None:
                episode = float(m.group(1))
            elif season is None:
                season = int(float(m.group(1)))
            continue
        m = _SXXEXX.search(field)
        if m:
            season = season or int(m.group(1))
            episode = episode or float(m.group(2))
            continue
        m = _SEASON_IN.search(field)
        if m and season is None:
            season = int(m.group(1))
        m = _EP_IN.search(field)
        if m and episode is None:
            episode = float(m.group(1))
        if lang is None:
            m = _LANG_WORD.search(field)
            if m:
                lang = _LANG_ALIASES.get(m.group(1).casefold())

    # The title field itself may carry the markers ("Solo Leveling S01E03").
    m = _SXXEXX.search(title)
    if m:
        season = season or int(m.group(1))
        episode = episode or float(m.group(2))
    if season is None:
        m = _SEASON_IN.search(title)
        if m:
            season = int(m.group(1))
    if episode is None:
        m = _EP_IN.search(title)
        if m:
            episode = float(m.group(1))
    if lang is None:
        m = _LANG_WORD.search(raw)
        if m:
            lang = _LANG_ALIASES.get(m.group(1).casefold())

    clean = _strip_markers(title) or title
    return SubRequest(clean, season, episode, lang)


# --------------------------------------------------------------------------
# Supabase (public, read-only)
# --------------------------------------------------------------------------
def configured() -> bool:
    return bool(config.SUPABASE_URL and config.SUPABASE_ANON_KEY)


def clear_cache() -> None:
    _CACHE.clear()


def _headers() -> dict[str, str]:
    key = config.SUPABASE_ANON_KEY
    return {"apikey": key, "Authorization": f"Bearer {key}"}


async def episodes(anime_id: int) -> list[dict] | None:
    """Every episode row of one anime with its subtitle tracks, or None on error."""
    if not configured():
        return None

    now = time.monotonic()
    hit = _CACHE.get(anime_id)
    if hit and hit[0] > now:
        return hit[1]

    url = f"{config.SUPABASE_URL}/rest/v1/episodes"
    params = {
        "anime_id": f"eq.{int(anime_id)}",
        "select": "episode_number,subtitles",
        "order": "episode_number.asc",
    }
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
            resp = await client.get(url, params=params, headers=_headers())
        if resp.status_code != 200:
            raise RuntimeError(f"supabase HTTP {resp.status_code}")
        rows = resp.json()
        if not isinstance(rows, list):
            raise RuntimeError("unexpected episodes payload")
    except Exception as exc:
        log.warning("subtitle episode list failed (anime %s): %s", anime_id, exc)
        _CACHE[anime_id] = (now + FAIL_TTL, None)
        return None

    _CACHE[anime_id] = (now + CACHE_TTL, rows)
    if len(_CACHE) > CACHE_MAX:
        oldest = min(_CACHE, key=lambda k: _CACHE[k][0])
        _CACHE.pop(oldest, None)
    return rows


def _same_episode(a, b: float) -> bool:
    try:
        return abs(float(a) - float(b)) < 0.001
    except (TypeError, ValueError):
        return False


async def for_episode(anime_id: int, number: float) -> dict:
    """Subtitle tracks of one episode plus the episode numbers that exist."""
    empty = {"ok": False, "found": False, "tracks": [], "available": []}
    rows = await episodes(anime_id)
    if rows is None:
        return empty

    available = [
        float(r["episode_number"])
        for r in rows
        if isinstance(r, dict) and r.get("episode_number") is not None
    ]
    row = next(
        (r for r in rows if isinstance(r, dict) and _same_episode(r.get("episode_number"), number)),
        None,
    )
    if row is None:
        return {"ok": True, "found": False, "tracks": [], "available": available}

    tracks = [
        t for t in (row.get("subtitles") or [])
        if isinstance(t, dict) and str(t.get("url") or "").strip()
    ]
    return {"ok": True, "found": True, "tracks": tracks, "available": available}


# --------------------------------------------------------------------------
# Picking and downloading a track
# --------------------------------------------------------------------------
def track_lang(track: dict) -> str:
    """'si' / 'en' / '' for a track, from lang code or label."""
    code = _lang_code(track.get("lang")) or _lang_code(track.get("label"))
    return code or ""


def track_label(track: dict) -> str:
    code = track_lang(track)
    if code in _LANG_LABEL:
        return _LANG_LABEL[code]
    label = str(track.get("label") or track.get("lang") or "Subtitle").strip()
    return label or "Subtitle"


def languages(tracks: list[dict]) -> list[str]:
    seen: list[str] = []
    for t in tracks:
        label = track_label(t)
        if label not in seen:
            seen.append(label)
    return seen


def pick(tracks: list[dict], want: str | None) -> tuple[dict | None, bool]:
    """
    Choose the track to send.

    Returns (track, requested_missing). When the asked-for language is not
    there, the default track is returned and requested_missing is True so the
    caption can say so instead of silently handing over the wrong language.
    """
    if not tracks:
        return None, False

    if want:
        for t in tracks:
            if track_lang(t) == want:
                return t, False
        return _default_track(tracks), True
    return _default_track(tracks), False


def _default_track(tracks: list[dict]) -> dict:
    for t in tracks:
        if t.get("default"):
            return t
    return tracks[0]


def _ep_label(episode: float | None) -> str:
    if episode is None:
        return "?"
    return str(int(episode)) if float(episode).is_integer() else str(episode)


def _ext_for(track: dict, data: bytes, url: str) -> str:
    for candidate in (track.get("filename"), urlparse(url).path):
        m = re.search(r"\.(vtt|srt)$", str(candidate or ""), re.IGNORECASE)
        if m:
            return "." + m.group(1).lower()
    head = data[:64].lstrip(b"\xef\xbb\xbf").lstrip()
    return ".vtt" if head[:6].upper() == b"WEBVTT" else ".srt"


def _safe_name(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", text)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" .")
    return cleaned[:90] or "subtitle"


def _base_filename(anime_title: str, req: SubRequest, track: dict) -> str:
    title = _safe_name(anime_title or req.title or "Anime")
    ep = _ep_label(req.episode)
    season = req.season
    if season is None:
        m = _SEASON_IN.search(anime_title or "")
        if m:
            season = int(m.group(1))
    if season:
        if req.episode is not None and float(req.episode).is_integer():
            marker = f"S{season:02d}E{int(req.episode):02d}"
        else:
            marker = f"S{season:02d}E{ep}"
    else:
        marker = f"E{ep}"
    return _safe_name(f"{title} - {marker} - {track_label(track)}")


async def download(track: dict, base_name: str) -> tuple[bytes, str] | None:
    """Fetch the subtitle bytes. Returns (data, filename) or None."""
    url = str(track.get("url") or "").strip()
    if not url:
        return None
    try:
        async with httpx.AsyncClient(timeout=DOWNLOAD_TIMEOUT, follow_redirects=True) as client:
            resp = await client.get(url)
    except Exception as exc:
        log.warning("subtitle download failed: %s", exc)
        return None
    if resp.status_code != 200:
        log.warning("subtitle download HTTP %s", resp.status_code)
        return None
    data = resp.content
    if not data or len(data) > MAX_BYTES:
        log.warning("subtitle file rejected (%d bytes)", len(data or b""))
        return None
    # A stale link can return 200 with an HTML error page; a real subtitle
    # always has at least one "start --> end" timing line.
    if b"-->" not in data[:50000]:
        log.warning("subtitle file has no cue timings - not a subtitle")
        return None
    ext = _ext_for(track, data, url)
    return data, _safe_name(base_name) + ext


# --------------------------------------------------------------------------
# The whole lookup
# --------------------------------------------------------------------------
async def resolve(value: str) -> dict:
    """
    Parse the tag and do all the work except talking.

    `reason` is one of: ok, no_episode, site_down, not_found, subs_unreachable,
    episode_missing, no_subs, download_failed.
    """
    req = parse_request(value)
    out: dict = {
        "req": req,
        "lookup": None,
        "hit": None,
        "found_episode": False,
        "tracks": [],
        "picked": None,
        "requested_missing": False,
        "languages": [],
        "available": [],
        "file": None,
        "filename": "",
        "reason": "ok",
    }
    if req.episode is None or not req.title:
        out["reason"] = "no_episode"
        return out

    lookup = await catalog.lookup(req.search_title())
    out["lookup"] = lookup
    if not lookup.get("ok"):
        out["reason"] = "site_down"
        return out
    hit = lookup.get("hit")
    if not hit:
        # "Solo Leveling Season 1" finds nothing, but the site has
        # "Solo Leveling S01" listed among the related matches.
        hit = _pick_other(lookup.get("others") or [], req.season)
    if not hit:
        out["reason"] = "not_found"
        return out
    out["hit"] = hit

    res = await for_episode(hit["id"], req.episode)
    out["available"] = res.get("available") or []
    if not res.get("ok"):
        out["reason"] = "subs_unreachable"
        return out
    if not res.get("found"):
        out["reason"] = "episode_missing"
        return out
    out["found_episode"] = True
    tracks = res.get("tracks") or []
    out["tracks"] = tracks
    if not tracks:
        out["reason"] = "no_subs"
        return out

    picked, missing = pick(tracks, req.lang)
    out["picked"] = picked
    out["requested_missing"] = missing
    out["languages"] = languages(tracks)
    if picked is None:
        out["reason"] = "no_subs"
        return out

    base = _base_filename(hit.get("title") or req.title, req, picked)
    dl = await download(picked, base)
    if dl is None:
        out["reason"] = "download_failed"
        return out
    out["file"] = dl
    out["filename"] = dl[1]
    return out


# --------------------------------------------------------------------------
# Text for the model + built-in Sinhala answers + buttons
# --------------------------------------------------------------------------
def _range_text(available: list[float]) -> str:
    nums = sorted(set(available))
    if not nums:
        return ""
    if len(nums) <= 6:
        return ", ".join(_ep_label(n) for n in nums)
    return f"{_ep_label(nums[0])} - {_ep_label(nums[-1])} ({len(nums)} episodes)"


def prompt_block(result: dict) -> str:
    """The second-pass prompt addition. English for precision; Sinhala in reply."""
    req: SubRequest = result["req"]
    ep = _ep_label(req.episode)
    hit = result.get("hit")
    reason = result["reason"]

    lines = ["", "=== SUBTITLE LOOKUP RESULT (live, just now) ==="]
    lines.append(
        f'Request: "{req.title}" | season={req.season or "-"} | episode={ep} | '
        f'language={_LANG_LABEL.get(req.lang or "", "any")}'
    )

    if reason == "no_episode":
        lines.append("No episode number was given.")
        lines.append(
            "Ask the user which episode they want the subtitles for (which episode "
            "number). Do not guess an episode."
        )
    elif reason == "site_down":
        lines.append("The site search could not be reached just now.")
        lines.append(
            "Tell the user you could not check at the moment. A search button is "
            "attached - do NOT paste the URL into your text."
        )
    elif reason == "not_found":
        lines.append(f'ON THE SITE: NO - "{req.search_title()}" is not in the catalogue.')
        lines.append(
            "Tell the user the anime is not on the site right now, gently. Search "
            "and request buttons are attached; do not paste the URLs."
        )
    elif reason == "subs_unreachable":
        lines.append(f"The anime IS on the site: {hit['title']} ({hit['url']})")
        lines.append("But the episode/subtitle list could not be loaded just now.")
        lines.append(
            "Tell the user you could not check the subtitles this moment - do NOT "
            "say there are no subtitles."
        )
    elif reason == "episode_missing":
        rng = _range_text(result.get("available") or [])
        lines.append(f"The anime IS on the site: {hit['title']} ({hit['url']})")
        lines.append(f"BUT episode {ep} is not there.")
        if rng:
            lines.append(f"Episodes that exist: {rng}")
        lines.append(
            f"Tell the user episode {ep} is not on the site right now"
            + (" and mention which episodes exist" if rng else "")
            + ". The anime page button is attached - do not paste the URL."
        )
    elif reason == "no_subs":
        lines.append(f"The anime IS on the site: {hit['title']} ({hit['url']})")
        lines.append(f"Episode {ep} exists, but it has NO subtitle files yet.")
        lines.append(
            "Tell the user there are no subtitles for that episode yet, and they "
            "can request them. Do not invent subtitles."
        )
    elif reason == "download_failed":
        lines.append(f"The anime IS on the site: {hit['title']} ({hit['url']})")
        lines.append(f"Episode {ep} HAS subtitles, but the file could not be downloaded just now.")
        lines.append(
            "Tell the user the subtitle exists but the file failed to load this "
            "time - ask them to try again in a bit. Do NOT say there are no subtitles."
        )
    else:
        picked = result["picked"]
        attached = track_label(picked)
        lines.append(f"The anime IS on the site: {hit['title']} ({hit['url']})")
        lines.append(
            f"Episode {ep} HAS a subtitle file and it is ATTACHED to your reply: "
            f"{result['filename']}"
        )
        lines.append(f"Language of the attached file: {attached}")
        if result.get("requested_missing"):
            want = _LANG_LABEL.get(req.lang or "", req.lang or "")
            lines.append(
                f"The user asked for {want}, but only {attached} exists for this "
                f"episode; the {attached} file is attached."
            )
        others = [
            l for l in result.get("languages") or [] if l.lower() != attached.lower()
        ]
        if others:
            lines.append(
                "Other subtitle languages for this episode: " + ", ".join(others)
                + " (not attached - the user can ask for them)."
            )
        lines.append(
            "Write a SHORT caption in Sinhala (one or two sentences) saying the "
            "subtitle file is attached, naming the anime and the episode, and "
            "mentioning the language. If the asked language was missing or another "
            "language exists, say that briefly. Do NOT paste any URL and do not "
            "describe the subtitle contents."
        )

    lines.append("The lookup is already done - do NOT write another [[...]] tag.")
    lines.append("Answer in Sinhala, in character, short and cute.")
    return "\n".join(lines)


def fallback_caption(result: dict) -> str:
    """Built-in Sinhala caption, used when the model returns nothing/cut off."""
    req: SubRequest = result["req"]
    hit = result.get("hit") or {}
    title = hit.get("title") or req.title or "ඒ anime"
    ep = _ep_label(req.episode)
    reason = result["reason"]

    if reason == "no_episode":
        return "මොන episode එකේ subtitle එකද ඕන? episode number එක කියන්න හොඳේ 🌸"
    if reason == "site_down":
        return "අනේ මට දැන් site එක බලාගන්න බැරි වුණා 😅 ටිකකින් ආයේ ඇහුවද?"
    if reason == "not_found":
        return (
            f"අනේ {req.search_title()} එක නම් site එකේ නැහැ 🌸 "
            "request page එකෙන් request කරන්න පුළුවන්."
        )
    if reason == "subs_unreachable":
        return "අනේ subtitle ටික බලාගන්න නම් දැන් බැරි වුණා 😅 ටිකකින් ආයේ ඇහුවද?"
    if reason == "episode_missing":
        return f"අනේ {title} එකේ episode {ep} එක නම් තාම site එකේ නැහැ 🌸"
    if reason == "no_subs":
        return (
            f"{title} episode {ep} එකට නම් subtitle තාම නැහැ හොඳේ 🌸 "
            "request page එකෙන් request කරන්න පුළුවන්."
        )
    if reason == "download_failed":
        return "අනේ subtitle file එක ගන්න නම් දැන් බැරි වුණා 😅 ටිකකින් ආයේ ඇහුවද?"

    picked = result.get("picked") or {}
    attached = track_label(picked)
    others = [
        l for l in result.get("languages") or [] if l.lower() != attached.lower()
    ]
    if result.get("requested_missing"):
        want = _LANG_LABEL.get(req.lang or "", req.lang or "")
        text = (
            f"{title} episode {ep} එකේ {want} subtitle නම් තාම නැහැ. "
            f"ඒත් {attached} එක නම් මේ file එකේ තියෙනවා 🌸"
        )
    else:
        text = f"අන්න {title} episode {ep} එකේ {attached} subtitle file එක 🌸"
    if others:
        text += f" {', '.join(others)} subtitle එකත් තියෙනවා, ඕන නම් කියන්න."
    return text


def buttons_for(result: dict) -> list[list[tuple[str, str]]]:
    """Inline buttons: the anime page, plus request/search where useful."""
    req: SubRequest = result["req"]
    hit = result.get("hit")
    lookup = result.get("lookup")
    reason = result["reason"]
    rows: list[list[tuple[str, str]]] = []

    if reason == "no_episode":
        return [[("🔍 Site එකේ search කරන්න", catalog.search_url(req.search_title()))]]
    if reason == "site_down":
        return [[("🔍 Site එකේ search කරන්න", catalog.search_url(req.search_title()))]]
    if reason == "not_found":
        return catalog.buttons_for(lookup)

    if hit and hit.get("url"):
        rows.append([("🎬 Anime එක බලන්න", hit["url"])])
    if reason in {"no_subs", "episode_missing", "download_failed", "subs_unreachable"}:
        rows.append([("📝 Request කරන්න", catalog.REQUEST_URL)])
    return rows
