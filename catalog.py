"""
Live lookup against the AniLanka site's own public search API.

The bot has no database, and embedding a snapshot of the catalogue would go
stale the moment an admin adds a title. So every "is this on the site?"
question is answered from the site itself:

    GET {SITE_URL}/api/search?q=<query>   ->   {"results": [ {...}, ... ]}

That is the same endpoint the site's search page uses, so the answer reflects
exactly what members can see, including the visibility rules the site applies.

Flow: the model cannot see the catalogue, so the persona tells it to emit
`[[site:Title]]` instead of guessing. bot.py catches that tag, calls lookup()
here, and gives her a second pass with the real result in the prompt.
"""

from __future__ import annotations

import asyncio
import difflib
import logging
import re
import time
from typing import NamedTuple
from urllib.parse import quote

import httpx

import config

log = logging.getLogger(__name__)

SITE_URL = config.SITE_URL.rstrip("/")
SEARCH_ENDPOINT = f"{SITE_URL}/api/search"
REQUEST_URL = f"{SITE_URL}/request"

# How long a search answer is reused. The catalogue changes rarely and the
# group tends to ask about the same few titles, so a few minutes is plenty.
CACHE_TTL = 300.0
# A failed request is remembered briefly so a dead site is not hammered by
# every message.
FAIL_TTL = 30.0
CACHE_MAX = 200
REQUEST_TIMEOUT = 10.0
# One quick retry: the site is a serverless function and the first hit after a
# quiet spell can take longer than a normal request.
RETRY_DELAY = 0.5

# query (casefolded) -> (expires_at, hits or None on failure)
_CACHE: dict[str, tuple[float, list[dict] | None]] = {}

# The model asks for a lookup by writing this on its own line.
#   [[site:Title]]   -> is this anime on the site?
#   [[genre:Action]] -> which anime of this genre are on the site?
#   [[sub:Title | S1 | E3 | Sinhala]] -> find a subtitle file in the channel
TAG_RE = re.compile(
    r"\[\[\s*(site|anime|genre|sub)\s*[:：]\s*([^\]\n]{1,200})\s*\]{0,2}",
    re.IGNORECASE,
)


class Request(NamedTuple):
    kind: str   # "site", "genre" or "sub"
    value: str


# Fields worth keeping from the API response. The description is kept (clipped)
# so an "explain this anime" answer can lean on the site's own synopsis.
_KEEP = (
    "id", "title", "romaji", "episodes", "format",
    "seasonYear", "status", "averageScore", "isDub", "quality", "genres",
    "description",
)
# How much of the site synopsis goes into the prompt block.
SYNOPSIS_MAX = 500

# "Season 2" typed by a human vs "Season 02" stored on the site. The site's
# search is a plain substring match, so without this a season request finds
# nothing at all.
_SEASON_RE = re.compile(r"\bseason\s*(\d{1,2})\b", re.IGNORECASE)


def _pad_season(query: str) -> str:
    return _SEASON_RE.sub(lambda m: f"season {int(m.group(1)):02d}", query)


def _split_season(query: str) -> tuple[str, int | None]:
    """'Jujutsu Kaisen Season 2' -> ('Jujutsu Kaisen', 2)"""
    match = _SEASON_RE.search(query)
    if not match:
        return query, None
    base = f"{query[:match.start()]} {query[match.end():]}".strip()
    return base, int(match.group(1))


def _season_of(hit: dict) -> int | None:
    match = _SEASON_RE.search(hit.get("title") or "")
    return int(match.group(1)) if match else None


def _norm(text: str) -> str:
    """Lowercase, drop punctuation, collapse spaces - for comparing titles."""
    text = (text or "").casefold()
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(text.split())


def search_url(query: str) -> str:
    """The site's own search page, for a title that is not in the catalogue."""
    return f"{SITE_URL}/search?q={quote(query.strip())}"


# --------------------------------------------------------------------------
# Tag handling
# --------------------------------------------------------------------------
def split_request(text: str) -> tuple[str, Request | None]:
    """
    Pull a `[[site:Title]]` or `[[genre:Action]]` request out of a reply.

    Returns (clean_text, Request or None). Mirrors stickers.split_tag: a tag
    the model forgot to close is still removed so it can never reach the chat.
    """
    if not text:
        return text, None

    match = TAG_RE.search(text)
    request = None
    if match:
        kind = match.group(1).lower()
        request = Request("site" if kind == "anime" else kind, match.group(2).strip())

    clean = TAG_RE.sub("", text) if match else text
    clean = re.sub(
        r"\[\[\s*(?:site|anime|genre|sub)[^\n]*", "", clean, flags=re.IGNORECASE
    )
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    return clean, request


# --------------------------------------------------------------------------
# Searching
# --------------------------------------------------------------------------
def _shape(item: dict) -> dict:
    hit = {k: item.get(k) for k in _KEEP if item.get(k) not in (None, "", [])}
    hit["title"] = str(hit.get("title") or "").strip()
    hit["url"] = f"{SITE_URL}/anime/{hit.get('id')}"
    # Wide banner for the chat card. The poster is the fallback for the few
    # titles that have no banner set.
    hit["image"] = str(
        item.get("bannerImage") or item.get("coverImage") or ""
    ).strip()
    hit["genres"] = [
        str(g).strip() for g in (item.get("genres") or []) if str(g).strip()
    ]
    desc = item.get("description")
    if isinstance(desc, str):
        desc = re.sub(r"<[^>]+>", " ", desc)
        desc = " ".join(desc.split())
    else:
        desc = ""
    hit["description"] = desc
    return hit


def _clip(text: str, limit: int = SYNOPSIS_MAX) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


async def search(query: str, *, limit: int = 5) -> list[dict] | None:
    """
    Search the site. Returns a list of hits (possibly empty), or None when the
    site could not be reached - the caller must tell those two apart.
    """
    q = " ".join((query or "").split())[:80]
    if not q:
        return []

    key = q.casefold()
    now = time.monotonic()
    cached = _CACHE.get(key)
    if cached and cached[0] > now:
        return cached[1]

    payload = None
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
                response = await client.get(
                    SEARCH_ENDPOINT,
                    params={"q": q},
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
                payload = response.json()
            last_exc = None
            break
        except Exception as exc:  # network, timeout, bad JSON, 5xx
            last_exc = exc
            if attempt == 0:
                await asyncio.sleep(RETRY_DELAY)
    if last_exc is not None:
        log.warning("catalog search failed for %r: %s", q, last_exc)
        _remember(key, now + FAIL_TTL, None)
        return None

    raw = payload.get("results") if isinstance(payload, dict) else None
    hits = [_shape(item) for item in (raw or []) if isinstance(item, dict)]
    hits = [h for h in hits if h.get("title") and h.get("id") is not None][:limit]

    _remember(key, now + CACHE_TTL, hits)
    return hits


def _remember(key: str, expires: float, value: list[dict] | None) -> None:
    if len(_CACHE) >= CACHE_MAX:
        # Cheapest possible eviction: drop whatever is already stale, then the
        # oldest entry. The cache is tiny so this never shows up in profiles.
        now = time.monotonic()
        for k in [k for k, (exp, _) in _CACHE.items() if exp <= now]:
            _CACHE.pop(k, None)
        if len(_CACHE) >= CACHE_MAX:
            _CACHE.pop(next(iter(_CACHE)), None)
    _CACHE[key] = (expires, value)


def clear_cache() -> None:
    _CACHE.clear()


# --------------------------------------------------------------------------
# Picking the right hit
# --------------------------------------------------------------------------
def _score(query: str, hit: dict) -> float:
    """
    How well does this hit answer the query?

    The site's search is a plain substring filter with no ranking, so the
    order it returns is essentially arbitrary. Without this, asking for
    "Attack on Titan" could surface "Attack On Titan Final Season : part 03"
    ahead of an exact match.
    """
    q = _norm(query)
    if not q:
        return 0.0

    best = 0.0
    for field in ("title", "romaji"):
        name = _norm(hit.get(field) or "")
        if not name:
            continue
        if name == q:
            return 1.0
        if name.startswith(q) or q.startswith(name):
            score = 0.92
        elif q in name or name in q:
            score = 0.85
        else:
            score = difflib.SequenceMatcher(None, q, name).ratio() * 0.8
        best = max(best, score)
    return best


def pick(query: str, hits: list[dict]) -> tuple[dict | None, list[dict]]:
    """Best hit for the query, plus the remaining hits worth mentioning."""
    if not hits:
        return None, []

    scored = sorted(hits, key=lambda h: _score(query, h), reverse=True)
    return scored[0], scored[1:]


async def lookup(query: str) -> dict:
    """
    Resolve a title against the site.

    Always returns a dict:
      {"ok": bool, "query": str, "hit": dict|None, "others": list, "loose": bool}
    `ok` is False only when the site could not be reached - which is a
    different answer from "not on the site" and must be worded differently.
    """
    failed = {"ok": False, "query": query, "hit": None, "others": [], "loose": False}

    hits = await search(query)
    if hits is None:
        return failed

    # "Season 2" vs the site's "Season 02". The site search is a literal
    # substring match, so without this a season request finds nothing.
    if not hits:
        padded = _pad_season(query)
        if padded != query:
            hits = await search(padded)
            if hits is None:
                return failed

    # Still nothing: the exact season may simply not exist. Look up the base
    # title so we can say which seasons DO exist instead of a flat "no".
    if not hits:
        base, season = _split_season(query)
        if base and season is not None:
            base_hits = await search(base)
            if base_hits is None:
                return failed
            same_season = [h for h in base_hits if _season_of(h) == season]
            if same_season:
                hits = same_season
            elif base_hits:
                return {
                    "ok": True,
                    "query": query,
                    "hit": None,
                    "others": base_hits[:3],
                    "loose": False,
                    "missing_season": season,
                }

    hit, others = pick(query, hits)
    score = _score(query, hit) if hit else 0.0
    return {
        "ok": True,
        "query": query,
        "hit": hit,
        "others": others[:3],
        # A weak score means the site matched on a description word rather
        # than the title, so the model should not state it as a certainty.
        "loose": bool(hit) and score < 0.6,
    }


async def by_genre(genre: str) -> dict:
    """
    Anime on the site in one genre.

    The site's search matches the word against title, romaji, description AND
    genres, so hits are filtered to those actually tagged with the genre -
    otherwise "romance" would return anything whose synopsis mentions the word.
    """
    failed = {"ok": False, "genre": genre, "items": [], "loose": []}

    hits = await search(genre, limit=8)
    if hits is None:
        return failed

    wanted = _norm(genre)
    tagged = [
        h for h in hits
        if wanted and any(_norm(g) == wanted for g in h.get("genres") or [])
    ]
    return {
        "ok": True,
        "genre": genre,
        "items": tagged,
        # Hits that matched only the description - shown as "not a genre here"
        # rather than passed off as the genre.
        "loose": [] if tagged else hits[:3],
    }


def ensure_link(text: str, hit: dict | None) -> str:
    """
    Make sure the page link is actually in the reply.

    Only used when no button could be attached. With buttons the link is
    carried by the keyboard instead, which the model cannot drop.
    """
    if not hit or not hit.get("url"):
        return text
    if hit["url"] in text:
        return text
    return f"{text}\n{hit['url']}".strip()


def _short(title: str, limit: int = 28) -> str:
    """Button labels must stay readable on a phone."""
    return title if len(title) <= limit else title[: limit - 1].rstrip() + "…"


def buttons_for(result: dict | None) -> list[list[tuple[str, str]]]:
    """
    Inline URL buttons for a lookup result.

    A tappable button beats a URL pasted into a chat message on a phone, and
    unlike generated text it can never be dropped or misspelled by the model.
    Rows are lists of (label, url) pairs.
    """
    if not result:
        return []

    query = result.get("query") or ""

    if not result.get("ok"):
        return [[("🔍 Site එකේ search කරන්න", search_url(query))]]

    hit = result.get("hit")
    others = result.get("others") or []

    if not hit:
        rows = [[(f"🎬 {_short(o['title'])}", o["url"])] for o in others[:3]]
        rows.append([
            ("🔍 Site එකේ search කරන්න", search_url(query)),
            ("📝 Request කරන්න", REQUEST_URL),
        ])
        return rows

    rows = [[("🎬 Anime එක බලන්න", hit["url"])]]
    # Other seasons / movies that matched are one tap away instead of a search.
    for other in others[:3]:
        rows.append([(f"🎬 {_short(other['title'])}", other["url"])])
    return rows


def genre_buttons(result: dict | None) -> list[list[tuple[str, str]]]:
    """One button per anime found for a genre."""
    if not result or not result.get("ok"):
        return []
    items = result.get("items") or []
    if not items:
        return [[("🔍 Site එකේ බලන්න", SITE_URL)]]
    return [
        [(f"🎬 {_short(item['title'])}", item["url"])]
        for item in items[:5]
    ]


def fallback_text(kind: str, value: str, result: dict | None) -> str:
    """
    A ready-made Sinhala answer built from the lookup data, used when the model
    returns nothing on the second pass (an empty Gemini reply used to surface as
    "හ්ම්ම්... ඒකට මට හරියට උත්තරයක් හිතාගන්න බැරි උනා"). The lookup has already
    succeeded, so the facts and buttons are known - no reason to give up.

    Same voice as the persona: no slang, one soft ending at most.
    """
    result = result or {}
    if kind == "genre":
        genre = result.get("genre") or value
        if not result.get("ok"):
            return "අනේ මට දැන් site එක බලාගන්න බැරි වුණා 😅 ටිකකින් ආයේ ඇහුවද?"
        items = result.get("items") or []
        if items:
            return (
                f"site එකේ {genre} anime {len(items)}ක් තියෙනවා 🌸 "
                "පහළ බටන් වලින් බලාගන්න හොඳේ!"
            )
        return (
            f"site එකේ {genre} anime නම් තාම නැහැ 🌸 "
            "ඕන එකක් request page එකෙන් request කරන්න පුළුවන්."
        )

    if not result.get("ok"):
        return "අනේ මට දැන් site එක බලාගන්න බැරි වුණා 😅 ටිකකින් ආයේ ඇහුවද?"

    hit = result.get("hit")
    if hit:
        return (
            f"ඔව්, {hit['title']} එක නම් site එකේ තියෙනවා! 🌸 "
            "පහළ බටන් එකෙන් බලාගන්න හොඳේ!"
        )

    query = result.get("query") or value
    others = result.get("others") or []
    if others:
        titles = ", ".join(o["title"] for o in others[:3])
        return (
            f"අනේ {query} එක නම් තාම site එකේ නැහැ. "
            f"ඒත් {titles} ටික නම් තියෙනවා හොඳේ 🌸"
        )
    return (
        f"අනේ {query} එක නම් site එකේ නැහැ 🌸 "
        "request page එකෙන් request කරන්න පුළුවන්."
    )


def strip_links(text: str, urls: list[str]) -> str:
    """
    Remove URLs that are now carried by buttons, so the link is not shown twice.

    Returns the tidied text, or the original if removing them would leave
    nothing to say.
    """
    cleaned = text
    for url in urls:
        if url and url in cleaned:
            cleaned = cleaned.replace(url, "")
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    cleaned = re.sub(r"\s+([,.!?…])", r"\1", cleaned)
    # "මෙන්න link එක: <url>" would otherwise be left hanging on its colon.
    cleaned = re.sub(r"\s*[:：\-–—]\s*$", "", cleaned)
    cleaned = cleaned.strip()
    return cleaned or text


# --------------------------------------------------------------------------
# Prompt block
# --------------------------------------------------------------------------
def prompt_block(query: str, result: dict) -> str:
    """
    The second-pass prompt addition. Written in English for precision; the
    persona already instructs the model to answer in Sinhala.

    The user may have asked two very different things about a title: "is it on
    the site?" or "tell me about this anime" (story, characters, rating). The
    block carries the live site facts either way, but tells her to answer the
    actual question - with her own anime knowledge when that is what was asked,
    not just "it is on the site".
    """
    lines = ["", "=== SITE LOOKUP RESULT (live, just now) ==="]
    lines.append(f'Lookup query: "{query}"')

    if not result.get("ok"):
        lines.append("The site search could not be reached just now.")
        lines.append(
            "If the user asked about the anime itself (story, characters, rating, "
            "is it good): answer from your OWN knowledge about that anime, and add "
            "that you could not check the site right now."
        )
        lines.append(
            "If the user only asked whether it is on the site / for the link: say "
            "you could not check at the moment. A search button is attached - do "
            "NOT paste the URL into your text."
        )
        lines.append(f"Search page: {search_url(query)}")
        lines.append("Do NOT say whether the title is or is not on the site.")
    elif not result.get("hit") and result.get("missing_season"):
        season = result["missing_season"]
        lines.append(f"ON THE SITE: NO - Season {season} of this anime is not there.")
        others = result.get("others") or []
        if others:
            lines.append("These related titles ARE on the site (each has a button):")
            for other in others:
                lines.append(f"  - {other['title']} -> {other['url']}")
            lines.append(
                f"Tell the user Season {season} is not on the site right now, but "
                "these other seasons/parts ARE - name them. Their buttons are "
                "attached, so do NOT paste the URLs into your text."
            )
        else:
            lines.append(
                f"Tell the user Season {season} is not on the site right now, gently."
            )
        lines.append(
            "If the user asked about the anime itself (story, characters, rating), "
            "answer that from your OWN knowledge as well."
        )
    elif not result.get("hit"):
        lines.append("ON THE SITE: NO - nothing in the catalogue matches this title.")
        lines.append(f"Search page: {search_url(query)}")
        lines.append(f"Request page: {REQUEST_URL}")
        lines.append(
            "If the user asked about the anime itself (story, characters, rating, "
            "is it good): STILL answer from your OWN knowledge about that anime - "
            "not being on the site does not stop you. Then mention gently that it "
            "is not on the site right now; the search and request links are "
            "attached as buttons, so do NOT paste the URLs into your text."
        )
        lines.append(
            "If the user only asked whether it is on the site: tell them it is not "
            "on the site right now, gently, and that they can request it."
        )
    else:
        hit = result["hit"]
        lines.append("ON THE SITE: YES")
        lines.append(f"Title: {hit['title']}")
        lines.append(f"Page link: {hit['url']}")

        facts: list[str] = []
        if hit.get("romaji"):
            facts.append(f"romaji {hit['romaji']}")
        if hit.get("format"):
            facts.append(str(hit["format"]))
        if hit.get("episodes"):
            facts.append(f"{hit['episodes']} episodes")
        if hit.get("seasonYear"):
            facts.append(f"year {hit['seasonYear']}")
        if hit.get("status"):
            facts.append(str(hit["status"]))
        if hit.get("averageScore"):
            facts.append(f"site score {hit['averageScore']}")
        if hit.get("isDub"):
            facts.append("has a dub")
        if hit.get("genres"):
            facts.append("genres " + ", ".join(hit["genres"]))
        if facts:
            lines.append("Details: " + " | ".join(facts))
        if hit.get("description"):
            lines.append(f"Site synopsis: {_clip(hit['description'])}")

        if result.get("loose"):
            lines.append(
                "NOTE: this is only a loose title match - say which title you found "
                "so the user can confirm it is the one they meant."
            )

        others = result.get("others") or []
        if others:
            lines.append("Other matches on the site:")
            for other in others:
                lines.append(f"  - {other['title']} -> {other['url']}")

        lines.append("Answer the user's ACTUAL question - do not just say 'it is on the site':")
        lines.append(
            "- Asked about the anime itself (tell me about it, story, characters, "
            "rating, is it good, should I watch it): write 4-6 natural Sinhala "
            "sentences (roughly 60-90 words). Cover: what the story is about, 2-3 "
            "main characters by name, how it is rated/received (use the site score "
            "if there is one and your own knowledge of its reputation), and that it "
            "is on AniLanka. Lean on your own knowledge of the anime - the site "
            "data alone is too thin."
        )
        lines.append(
            "- Asked only whether it is on the site / can I watch it / for the "
            "link: keep it short - yes, it is on the site."
        )
        lines.append(
            "The page link is attached to your reply as a tappable button and the "
            "anime's banner image is sent with it - do NOT paste the URL into your "
            "text and do not describe the picture."
        )

    lines.append("The lookup is already done - do NOT write another [[site:...]] tag.")
    lines.append(
        "Answer in Sinhala, in character. Short and cute for a simple question; "
        "give the fuller 4-6 sentence answer when the user asked about the anime itself."
    )
    return "\n".join(lines)


def genre_prompt_block(genre: str, result: dict) -> str:
    """
    The second-pass prompt addition for a genre listing. Written in English
    for precision; the persona already instructs the model to answer in Sinhala.
    """
    lines = ["", "=== GENRE LOOKUP RESULT (live, just now) ==="]
    lines.append(f'Genre asked about: "{genre}"')

    if not result.get("ok"):
        lines.append("The site search could not be reached just now.")
        lines.append(
            "Tell the user you could not check at the moment - do NOT claim there "
            "are no anime of that genre."
        )
    else:
        items = result.get("items") or []
        if items:
            lines.append(f"Anime on AniLanka tagged '{genre}' ({len(items)} found):")
            for i, item in enumerate(items, 1):
                facts = []
                if item.get("episodes"):
                    facts.append(f"{item['episodes']} eps")
                if item.get("seasonYear"):
                    facts.append(str(item["seasonYear"]))
                suffix = f" ({', '.join(facts)})" if facts else ""
                lines.append(f"  {i}. {item['title']}{suffix} -> {item['url']}")
            lines.append(
                "Tell the user these are on the site in this genre. Name 3-5 of "
                "them naturally, as a chat message - not a numbered list. Buttons "
                "with their pages are attached, so do NOT paste the URLs into "
                "your text. If there are only one or two, say that is all there "
                "is right now."
            )
        else:
            loose = result.get("loose") or []
            lines.append(f"ON THE SITE: nothing is tagged '{genre}' right now.")
            if loose:
                lines.append(
                    "These matched the word but are NOT tagged with that genre "
                    "(do not present them as this genre):"
                )
                for item in loose:
                    lines.append(f"  - {item['title']}")
            lines.append(
                "Tell the user there are no anime of that genre on the site yet, "
                "and that they can request one on the request page. Do not invent "
                "titles."
            )

    lines.append("The lookup is already done - do NOT write another [[...]] tag.")
    lines.append("Answer in Sinhala, in character, short and cute.")
    return "\n".join(lines)
