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

import difflib
import logging
import re
import time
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
REQUEST_TIMEOUT = 8.0

# query (casefolded) -> (expires_at, hits or None on failure)
_CACHE: dict[str, tuple[float, list[dict] | None]] = {}

# The model asks for a lookup by writing this on its own line.
TAG_RE = re.compile(
    r"\[\[\s*(?:site|anime)\s*[:：]\s*([^\]\n]{1,80})\s*\]{0,2}",
    re.IGNORECASE,
)

# Fields worth keeping from the API response. The full payload carries long
# Sinhala synopses and image URLs we have no use for.
_KEEP = (
    "id", "title", "romaji", "episodes", "format",
    "seasonYear", "status", "averageScore", "isDub", "quality",
)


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
def split_tag(text: str) -> tuple[str, str | None]:
    """
    Pull a `[[site:Title]]` request out of a reply.

    Returns (clean_text, query_or_None). Mirrors stickers.split_tag: a tag the
    model forgot to close is still removed so it can never reach the chat.
    """
    if not text:
        return text, None

    match = TAG_RE.search(text)
    query = match.group(1).strip() if match else None

    clean = TAG_RE.sub("", text) if match else text
    clean = re.sub(r"\[\[\s*(?:site|anime)[^\n]*", "", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    return clean, (query or None)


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
    return hit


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

    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
            response = await client.get(
                SEARCH_ENDPOINT,
                params={"q": q},
                headers={"Accept": "application/json"},
            )
            response.raise_for_status()
            payload = response.json()
    except Exception as exc:  # network, timeout, bad JSON, 5xx
        log.warning("catalog search failed for %r: %s", q, exc)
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
    hits = await search(query)
    if hits is None:
        return {"ok": False, "query": query, "hit": None, "others": [], "loose": False}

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
    if not hit:
        return [[
            ("🔍 Site එකේ search කරන්න", search_url(query)),
            ("📝 Request කරන්න", REQUEST_URL),
        ]]

    rows: list[list[tuple[str, str]]] = [[("🎬 Anime එක බලන්න", hit["url"])]]
    # Other seasons / movies that matched are one tap away instead of a search.
    for other in (result.get("others") or [])[:3]:
        title = other["title"]
        label = title if len(title) <= 28 else title[:27].rstrip() + "…"
        rows.append([(f"🎬 {label}", other["url"])])
    return rows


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
    """
    lines = ["", "=== SITE LOOKUP RESULT (live, just now) ==="]
    lines.append(f'Lookup query: "{query}"')

    if not result.get("ok"):
        lines.append("The site search could not be reached just now.")
        lines.append(
            "Tell the user you could not check at the moment. A search button is "
            "attached to your reply - do NOT paste the URL into your text."
        )
        lines.append(f"Search page: {search_url(query)}")
        lines.append("Do NOT say whether the title is or is not on the site.")
    elif not result.get("hit"):
        lines.append("ON THE SITE: NO - nothing in the catalogue matches this title.")
        lines.append(f"Search page: {search_url(query)}")
        lines.append(f"Request page: {REQUEST_URL}")
        lines.append(
            "Tell the user it is not on the site right now, gently. The search "
            "and request links are attached as buttons, so do NOT paste the URLs "
            "into your text - just mention that they can search or request it."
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
            facts.append(f"score {hit['averageScore']}")
        if hit.get("isDub"):
            facts.append("has a dub")
        if facts:
            lines.append("Details: " + " | ".join(facts))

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

        lines.append(
            "Tell the user it IS on the site. The page link is attached to your "
            "reply as a tappable button automatically, and the anime's banner "
            "image is sent with it - do NOT paste the URL into your text and do "
            "not describe the picture. You may mention the episode count or year."
        )

    lines.append("The lookup is already done - do NOT write another [[site:...]] tag.")
    lines.append("Answer in Sinhala, in character, short and cute.")
    return "\n".join(lines)
