"""
Tests for the AniLanka catalogue lookup (catalog.py).

    python test_catalog.py

No network: the site's API is faked, so this runs anywhere. The two things
worth protecting are:

  * "not on the site" and "could not check" must stay distinguishable. The
    first is a fact, the second is an apology - saying one when the other is
    true makes the bot lie about the catalogue.
  * the page link must survive into the reply, because sending the link is
    the whole point of the feature.
"""

from __future__ import annotations

import asyncio
import json

import bot
import catalog
import stickers

_passed = 0
_failed = 0


def check(label: str, got, want) -> None:
    global _passed, _failed
    if got == want:
        _passed += 1
        print(f"  OK     {label}")
    else:
        _failed += 1
        print(f"  FAIL   {label}\n           got  {got!r}\n           want {want!r}")


# --------------------------------------------------------------------------
# A fake of the site's /api/search response
# --------------------------------------------------------------------------
SAMPLE = [
    {
        "id": 70,
        "title": "Attack On Titan Final Season : part 03",
        "romaji": "",
        "description": "අවසන් කොටසේ කතාව ටයිටන්ස් ලා සහ එල්ඩියා අතර අවසන් සටන ගැන ය.",
        "episodes": 2,
        "format": "SPECIAL",
        "seasonYear": 2023,
        "status": "FINISHED",
        "averageScore": 9.1,
        "isDub": False,
        "quality": "HD",
        "genres": ["Action", "Drama"],
        "bannerImage": "https://example.invalid/banner.jpg",
    },
    {
        "id": 2,
        "title": "Witch Hat Atelier",
        "romaji": "",
        "episodes": 13,
        "format": "TV",
        "seasonYear": 2026,
        "status": "FINISHED",
        "averageScore": 8.5,
        "isDub": False,
        "quality": "HD",
    },
]


class FakeResponse:
    def __init__(self, payload, status: int = 200) -> None:
        self._payload = payload
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class FakeClient:
    """Stands in for httpx.AsyncClient inside catalog.search."""

    calls: list[dict] = []
    mode = "ok"          # ok | error | empty
    payload: list = SAMPLE
    # Optional: q -> list of raw result dicts, for tests that need the site to
    # answer differently for different queries (e.g. "Season 2" vs "Season 02").
    router = None
    # Raise on the first N calls, then behave normally (retry test).
    fail_first = 0

    def __init__(self, *args, **kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, params=None, headers=None):
        FakeClient.calls.append({"url": url, "params": params})
        if FakeClient.fail_first > 0:
            FakeClient.fail_first -= 1
            raise RuntimeError("temporary timeout")
        if FakeClient.mode == "error":
            raise RuntimeError("connection refused")
        if FakeClient.mode == "empty":
            return FakeResponse({"results": []})
        if FakeClient.router is not None:
            return FakeResponse({"results": FakeClient.router((params or {}).get("q", ""))})
        return FakeResponse({"results": FakeClient.payload})


def with_fake_site():
    catalog.httpx.AsyncClient = FakeClient  # type: ignore[assignment]
    catalog.clear_cache()
    FakeClient.calls = []
    FakeClient.router = None
    FakeClient.fail_first = 0


# --------------------------------------------------------------------------
def test_tag_parsing() -> None:
    print("\n[[site:Title]] / [[genre:Action]] tag handling")

    clean, req = catalog.split_request("[[site:Witch Hat Atelier]]")
    check("bare tag -> kind site", req.kind, "site")
    check("bare tag -> query", req.value, "Witch Hat Atelier")
    check("bare tag -> no leftover text", clean, "")

    clean, req = catalog.split_request("ඉන්නකෝ බලන්නම් 🌸\n[[site:Jujutsu Kaisen]]")
    check("tag with text keeps the text", clean, "ඉන්නකෝ බලන්නම් 🌸")
    check("tag with text -> query", req.value, "Jujutsu Kaisen")

    clean, req = catalog.split_request("[[ anime : Naruto ]]")
    check("spaces and 'anime' spelling", req.value, "Naruto")
    check("'anime' normalises to site", req.kind, "site")

    clean, req = catalog.split_request("[[site:Naruto")
    check("unclosed tag still parsed", req.value, "Naruto")
    check("unclosed tag never shown", clean, "")

    clean, req = catalog.split_request("මේකේ tag එකක් නෑ")
    check("no tag -> None", req, None)
    check("no tag -> text untouched", clean, "මේකේ tag එකක් නෑ")

    # Genre requests
    clean, req = catalog.split_request("[[genre:Action]]")
    check("genre tag -> kind genre", req.kind, "genre")
    check("genre tag -> value", req.value, "Action")
    check("genre tag -> stripped", clean, "")

    # A sticker tag must not be mistaken for a site tag.
    _, req = catalog.split_request("හරි 😅 [[sticker:😅]]")
    check("sticker tag is not a lookup tag", req, None)


def test_ranking() -> None:
    print("\nbest-hit selection (the site's own search has no ranking)")

    hits = [catalog._shape(i) for i in SAMPLE]

    hit, others = catalog.pick("Witch Hat Atelier", hits)
    check("exact title wins", hit["title"], "Witch Hat Atelier")
    check("url points at the anime page", hit["url"].endswith("/anime/2"), True)
    check("other results are offered", len(others), 1)

    hit, _ = catalog.pick("witch hat", hits)
    check("prefix query matches", hit["id"], 2)

    hit, _ = catalog.pick("Attack On Titan", hits)
    check("partial query matches the longer title", hit["id"], 70)

    # An exact title must beat a longer title that merely contains it.
    both = [
        catalog._shape({"id": 1, "title": "Naruto Shippuden"}),
        catalog._shape({"id": 2, "title": "Naruto"}),
    ]
    hit, _ = catalog.pick("Naruto", both)
    check("exact beats contains", hit["id"], 2)

    check("no hits -> no pick", catalog.pick("x", [])[0], None)


def test_shape_strips_payload() -> None:
    print("\nonly useful fields reach the prompt")

    hit = catalog._shape(SAMPLE[0])
    check("description kept for the prompt", hit["description"], SAMPLE[0]["description"])
    check("raw image keys dropped", "bannerImage" in hit, False)
    check("episodes kept", hit["episodes"], 2)
    check("url built from id", hit["url"], f"{catalog.SITE_URL}/anime/70")
    check("banner kept as the card image", hit["image"], SAMPLE[0]["bannerImage"])

    # HTML tags and runs of whitespace are cleaned out of the synopsis.
    dirty = catalog._shape({"id": 3, "title": "X", "description": "<p>Hello   <b>world</b></p>"})
    check("synopsis tags stripped", dirty["description"], "Hello world")
    check("no description -> empty string", catalog._shape({"id": 4, "title": "Y"})["description"], "")

    # Titles with no banner fall back to the poster.
    poster_only = catalog._shape({
        "id": 9, "title": "No Banner", "coverImage": "https://img.invalid/poster.jpg",
    })
    check("cover used when no banner", poster_only["image"], "https://img.invalid/poster.jpg")

    no_image = catalog._shape({"id": 10, "title": "Nothing"})
    check("no image at all -> empty string", no_image["image"], "")


async def test_search_ok_and_cache() -> None:
    print("\nsearch: happy path and caching")

    with_fake_site()
    FakeClient.mode = "ok"

    hits = await catalog.search("Witch Hat Atelier")
    check("results parsed", len(hits), 2)
    check("request went to the site API", FakeClient.calls[0]["url"], catalog.SEARCH_ENDPOINT)
    check("query passed as ?q=", FakeClient.calls[0]["params"], {"q": "Witch Hat Atelier"})

    hits_again = await catalog.search("witch hat atelier")
    check("second call served from cache", len(FakeClient.calls), 1)
    check("cached value returned", len(hits_again), 2)


async def test_search_failure_is_not_empty() -> None:
    print("\nsearch: failure must be distinguishable from 'no results'")

    with_fake_site()
    FakeClient.mode = "error"

    got = await catalog.search("Naruto")
    check("network failure -> None", got, None)

    with_fake_site()
    FakeClient.mode = "empty"
    got = await catalog.search("Naruto")
    check("no results -> empty list", got, [])

    check("empty query short-circuits", await catalog.search("   "), [])


async def test_search_retries_once() -> None:
    print("\nsearch: one retry after a network error")

    old_delay = catalog.RETRY_DELAY
    catalog.RETRY_DELAY = 0.0
    try:
        with_fake_site()
        FakeClient.mode = "ok"
        FakeClient.fail_first = 1
        hits = await catalog.search("Witch Hat Atelier")
        check("retry recovered the search", len(hits), 2)
        check("asked twice", len(FakeClient.calls), 2)

        with_fake_site()
        FakeClient.mode = "error"
        got = await catalog.search("Naruto")
        check("persistent failure -> None", got, None)
        check("two attempts made", len(FakeClient.calls), 2)
    finally:
        catalog.RETRY_DELAY = old_delay


async def test_lookup_outcomes() -> None:
    print("\nlookup: found / not found / unreachable")

    with_fake_site()
    FakeClient.mode = "ok"
    res = await catalog.lookup("Witch Hat Atelier")
    check("found -> ok", res["ok"], True)
    check("found -> hit set", res["hit"]["id"], 2)
    check("found -> not loose", res["loose"], False)

    with_fake_site()
    FakeClient.mode = "empty"
    res = await catalog.lookup("Naruto")
    check("not on site -> ok (the check itself worked)", res["ok"], True)
    check("not on site -> no hit", res["hit"], None)

    with_fake_site()
    FakeClient.mode = "error"
    res = await catalog.lookup("Naruto")
    check("site unreachable -> ok False", res["ok"], False)
    check("site unreachable -> no hit", res["hit"], None)

    # A description-only match is flagged so she does not state it as fact.
    with_fake_site()
    FakeClient.mode = "ok"
    res = await catalog.lookup("zzzzzz")
    check("loose match flagged", res["loose"], True)


def test_prompt_block() -> None:
    print("\nwhat the model is told about the result")

    hit = catalog._shape(SAMPLE[1])

    block = catalog.prompt_block("Witch Hat Atelier", {
        "ok": True, "query": "Witch Hat Atelier", "hit": hit,
        "others": [], "loose": False,
    })
    check("yes case says YES", "ON THE SITE: YES" in block, True)
    check("yes case includes the page link", hit["url"] in block, True)
    check("yes case forbids a second tag", "do NOT write another" in block, True)
    check("yes case tells her a banner is attached", "banner" in block.lower(), True)
    check("episode count offered", "13 episodes" in block, True)
    check("info question: uses own knowledge", "your own knowledge" in block, True)
    check("info question: names characters", "characters" in block.lower(), True)
    check("info question: not just 'on the site'", "do not just say" in block.lower(), True)

    # The site synopsis reaches the block (clipped), so an "explain it" answer
    # has the site's own facts to lean on.
    syn_hit = catalog._shape(SAMPLE[0])
    block_syn = catalog.prompt_block("Attack on Titan", {
        "ok": True, "query": "Attack on Titan", "hit": syn_hit,
        "others": [], "loose": False,
    })
    check("synopsis reaches the prompt", SAMPLE[0]["description"] in block_syn, True)
    check("genres listed", "genres" in block_syn, True)
    long_hit = catalog._shape({"id": 8, "title": "Long", "description": "අ" * 900})
    block_long = catalog.prompt_block("Long", {
        "ok": True, "query": "Long", "hit": long_hit, "others": [], "loose": False,
    })
    syn_line = [ln for ln in block_long.splitlines() if ln.startswith("Site synopsis:")][0]
    check("synopsis clipped to the limit", len(syn_line) <= catalog.SYNOPSIS_MAX + 20, True)

    block = catalog.prompt_block("Naruto", {
        "ok": True, "query": "Naruto", "hit": None, "others": [], "loose": False,
    })
    check("no case says NO", "ON THE SITE: NO" in block, True)
    check("no case gives the search link", "/search?q=Naruto" in block, True)
    check("no case gives the request page", catalog.REQUEST_URL in block, True)
    check("no case has no anime link", "/anime/" in block, False)
    check("no case still allows own knowledge", "OWN knowledge" in block, True)

    block = catalog.prompt_block("Naruto", {
        "ok": False, "query": "Naruto", "hit": None, "others": [], "loose": False,
    })
    check("unreachable case admits it", "could not be reached" in block, True)
    check("unreachable case forbids a verdict", "Do NOT say whether" in block, True)
    check("unreachable case allows own knowledge", "OWN knowledge" in block, True)


def test_ensure_link() -> None:
    print("\nthe link always makes it into the reply")

    hit = {"url": "https://anilanka.netlify.app/anime/2"}

    kept = catalog.ensure_link("ඔව් තියෙනවා! https://anilanka.netlify.app/anime/2", hit)
    check("existing link left alone", kept.count("/anime/2"), 1)

    added = catalog.ensure_link("ඔව් තියෙනවා!", hit)
    check("missing link appended", added.endswith(hit["url"]), True)
    check("text kept before the link", added.startswith("ඔව් තියෙනවා!"), True)

    check("no hit -> untouched", catalog.ensure_link("හරි", None), "හරි")
    check("no hit -> untouched (empty)", catalog.ensure_link("හරි", {}), "හරි")


def test_urls() -> None:
    print("\nURLs")

    check("search url encodes spaces", catalog.search_url("Witch Hat Atelier").count("%20"), 2)
    check("search url rooted at site", catalog.search_url("x").startswith(catalog.SITE_URL), True)
    check("endpoint is the site's own api", catalog.SEARCH_ENDPOINT.endswith("/api/search"), True)


def test_buttons() -> None:
    print("\nURL buttons")

    hit = catalog._shape(SAMPLE[1])
    other = catalog._shape(SAMPLE[0])

    rows = catalog.buttons_for({"ok": True, "query": "Witch Hat Atelier",
                                "hit": hit, "others": [other], "loose": False})
    check("found -> one button per row", len(rows), 2)
    check("first button opens the anime page", rows[0][0][1], hit["url"])
    check("label mentions watching", "බලන්න" in rows[0][0][0], True)
    check("other matches get their own button", rows[1][0][1], other["url"])

    rows = catalog.buttons_for({"ok": True, "query": "Naruto",
                                "hit": None, "others": [], "loose": False})
    check("not found -> two buttons", len(rows[0]), 2)
    check("not found -> search url", "/search?q=Naruto" in rows[0][0][1], True)
    check("not found -> request url", rows[0][1][1].endswith("/request"), True)

    rows = catalog.buttons_for({"ok": False, "query": "Naruto",
                                "hit": None, "others": [], "loose": False})
    check("unreachable -> search only", len(rows[0]), 1)
    check("unreachable -> search url", "/search?q=Naruto" in rows[0][0][1], True)

    check("no lookup -> no buttons", catalog.buttons_for(None), [])

    # Many matches must not turn into a wall of buttons.
    many = [catalog._shape({"id": i, "title": f"Title {i}"}) for i in range(1, 9)]
    rows = catalog.buttons_for({"ok": True, "query": "Title",
                                "hit": many[0], "others": many[1:], "loose": False})
    check("other matches capped", len(rows), 4)

    # Long titles are shortened so the button stays readable.
    long_title = catalog._shape({"id": 5, "title": "A Very Long Anime Title That Goes On And On Forever"})
    rows = catalog.buttons_for({"ok": True, "query": "x", "hit": hit,
                                "others": [long_title], "loose": False})
    check("long title truncated", len(rows[1][0][0]) <= 34, True)
    check("long title ends with ellipsis", rows[1][0][0].endswith("…"), True)


def test_strip_links() -> None:
    print("\nURLs carried by buttons are removed from the text")

    url = "https://anilanka.netlify.app/anime/2"
    text = f"අම්මෝ ඔව්, තියෙනවා! මෙන්න link එක {url} 🌸"
    stripped = catalog.strip_links(text, [url])
    check("url removed from text", url in stripped, False)
    check("words kept", "තියෙනවා" in stripped, True)
    check("no double spaces left", "  " in stripped, False)

    search = catalog.search_url("Naruto")
    text = f"නෑ නේ. මෙන්න search: {search}"
    check("search url removed", search in catalog.strip_links(text, [search]), False)

    # If the URL was the whole message, keep it rather than sending nothing.
    check("url-only text is kept", catalog.strip_links(url, [url]), url)
    check("no urls -> untouched", catalog.strip_links("හරි", []), "හරි")

    dangling = catalog.strip_links(f"මෙන්න link එක: {url}", [url])
    check("dangling colon removed", dangling.endswith(":"), False)
    check("words before it kept", "මෙන්න link එක" in dangling, True)


def test_keyboard() -> None:
    print("\ninline keyboard construction")

    kb = bot._keyboard([[("🎬 Watch", "https://anilanka.netlify.app/anime/2")]])
    check("keyboard built", kb is not None, True)
    button = kb.inline_keyboard[0][0]
    check("button label", button.text, "🎬 Watch")
    check("button is a url button", button.url, "https://anilanka.netlify.app/anime/2")
    check("no buttons -> None", bot._keyboard([]), None)
    check("None -> None", bot._keyboard(None), None)

    kb = bot._keyboard([[
        ("A", "https://a.invalid"), ("B", "https://b.invalid"),
    ]])
    check("two buttons share a row", len(kb.inline_keyboard[0]), 2)


def test_loading_text() -> None:
    print("\nplaceholder text")

    # Random, personal lines: several templates, each with a named and a plain
    # form, and no template ever repeats back to back.
    check("several placeholder lines", len(bot._LOADING_LINES) >= 5, True)
    named = [w for w, _ in bot._LOADING_LINES]
    plain = [p for _, p in bot._LOADING_LINES]
    check("every named line greets the asker", all("{name}" in w for w in named), True)
    check("no placeholder left unformatted", all("{name}" not in p for p in plain), True)
    check("all lines are distinct", len(set(named + plain)) == 2 * len(named), True)
    check("lines are non-empty", all(w.strip() and p.strip() for w, p in bot._LOADING_LINES), True)

    # The asker's name is used, and only the asker's name.
    seen_names = [bot._loading_line("Akila") for _ in range(30)]
    check("named line includes the asker", all("Akila" in s for s in seen_names), True)
    check("no literal placeholder left", any("{name}" in s for s in seen_names), False)
    check("named picks come from the templates",
          all(any(s == w.format(name="Akila") for w, _ in bot._LOADING_LINES) for s in seen_names), True)
    check("no name -> plain line", bot._loading_line("") in plain, True)
    check("no name -> no dangling comma", bot._loading_line("").startswith(","), False)

    # Never the same line twice in a row.
    picks = [bot._loading_line("Akila") for _ in range(40)]
    check("never repeats the same line twice in a row",
          any(a == b for a, b in zip(picks, picks[1:])), False)
    check("all lines actually get used", len(set(picks)), len(bot._LOADING_LINES))

    # Name clean-up.
    class FakeUser:
        def __init__(self, first_name):
            self.first_name = first_name

    check("name trimmed", bot._asker_name(FakeUser("  Akila  ")), "Akila")
    check("newlines collapsed", bot._asker_name(FakeUser("Akila\nWiduruwan")), "Akila Widuruwan")
    check("missing name -> empty", bot._asker_name(FakeUser(None)), "")
    check("long name clipped", len(bot._asker_name(FakeUser("x" * 100))), 24)

    # Big-dot animation.
    check("placeholder asks for a moment", "පොඩ්ඩක් ඉන්න" in bot._LOADING_BASE, True)
    check("placeholder promises a quick check", "බලන්නම්" in bot._LOADING_BASE, True)
    check("dot frames differ", len(set(bot._DOTS)) == 4, True)
    check("dot frames use the big dot and grow", list(bot._DOTS), ["", " ●", " ●●", " ●●●"])
    check("no small-dot frames left", any("." in d for d in bot._DOTS), False)
    check("frame 0 is the bare text", bot._loading_text(0), bot._LOADING_BASE)
    check("frame 2 adds two big dots", bot._loading_text(2), bot._LOADING_BASE + " ●●")
    check("frames cycle", bot._loading_text(4), bot._LOADING_BASE)
    check("custom base keeps its own text", bot._loading_text(1, "ඉන්න Akila... මන් බලන්නම්"),
          "ඉන්න Akila... මන් බලන්නම් ●")
    check("no hourglass left", "⏳" in bot._LOADING_BASE + "".join(bot._DOTS), False)
    banned = ("බං", "බන්", "මචං", "මචන්", "අඩෝ", "යකෝ", "බොස්")
    joined = " ".join(named + plain)
    check("no slang in placeholder lines", any(b in joined for b in banned), False)
    check("thinking emoji is a real pack mood",
          stickers.pack.pick(bot._THINKING_EMOJI) is not None
          if stickers.pack.loaded else True, True)
    check("thinking emoji is 🤔", bot._THINKING_EMOJI, "🤔")


class FakePhotoMsg:
    """Captures reply_photo / reply_text instead of calling Telegram."""

    def __init__(self, fail: bool = False) -> None:
        self.calls: list[dict] = []
        self.fail = fail

    async def reply_photo(self, **kwargs):
        if self.fail:
            raise RuntimeError("telegram rejected the photo")
        self.calls.append({"kind": "photo", **kwargs})

    async def reply_text(self, text, **kwargs):
        self.calls.append({"kind": "text", "text": text})


async def test_banner_send() -> None:
    print("\nthe banner is sent with the reply as its caption")

    buttons = [[("🎬 Anime එක බලන්න", "https://anilanka.netlify.app/anime/2")]]
    msg = FakePhotoMsg()
    ok = await bot._send_photo(msg, "අම්මෝ ඔව් තියෙනවා 🌸", "https://img.invalid/b.jpg", buttons)

    check("send reports success", ok, True)
    check("one message sent", len(msg.calls), 1)
    call = msg.calls[0]
    check("it is a photo", call["kind"], "photo")
    check("photo url passed through", call["photo"], "https://img.invalid/b.jpg")
    check("reply text is the caption", call["caption"], "අම්මෝ ඔව් තියෙනවා 🌸")
    check("buttons attached to the photo", call["reply_markup"] is not None, True)
    check("button url survives", call["reply_markup"].inline_keyboard[0][0].url,
          "https://anilanka.netlify.app/anime/2")
    check("quotes the user's message", call["do_quote"], True)

    # A refused photo must report failure so the caller can fall back to text.
    msg = FakePhotoMsg(fail=True)
    ok = await bot._send_photo(msg, "හරි", "https://img.invalid/b.jpg", buttons)
    check("refused photo -> False", ok, False)
    check("nothing was sent", msg.calls, [])


async def test_long_caption() -> None:
    print("\na caption over 1024 chars spills into a second message")

    long_text = "අ" * 1500
    caption, rest = bot._split_caption(long_text)
    check("caption fits the limit", len(caption) <= 1024, True)
    check("leftover is non-empty", len(rest) > 0, True)
    check("nothing lost", len(caption) + len(rest) >= 1500, True)

    short = "කෙටි උත්තරයක් 🌸"
    check("short text is one caption", bot._split_caption(short), (short, ""))

    msg = FakePhotoMsg()
    await bot._send_photo(msg, long_text, "https://img.invalid/b.jpg", None)
    kinds = [c["kind"] for c in msg.calls]
    check("photo first, then text", kinds, ["photo", "text"])
    check("caption within limit", len(msg.calls[0]["caption"]) <= 1024, True)
    check("remainder sent as text", msg.calls[1]["text"], rest)


def test_season_helpers() -> None:
    print("\nseason numbers (the site stores 'Season 02', people type 'Season 2')")

    check("season 2 padded to 02", catalog._pad_season("Jujutsu Kaisen Season 2"),
          "Jujutsu Kaisen season 02")
    check("already padded untouched", catalog._pad_season("Jujutsu Kaisen Season 01"),
          "Jujutsu Kaisen season 01")
    check("no season -> unchanged", catalog._pad_season("Naruto"), "Naruto")

    base, num = catalog._split_season("Jujutsu Kaisen Season 2")
    check("base title split off", base, "Jujutsu Kaisen")
    check("season number parsed", num, 2)
    check("no season -> None", catalog._split_season("Naruto")[1], None)
    check("season of a hit", catalog._season_of({"title": "Jujutsu Kaisen Season 02"}), 2)
    check("season of a hit with none", catalog._season_of({"title": "Your Name"}), None)


async def test_season_lookup() -> None:
    print("\nseason lookups survive the zero-padding gap")

    # The site answers only the zero-padded form - exactly what happens live.
    def router(q: str):
        if q.lower() == "jujutsu kaisen season 02":
            return [{"id": 41, "title": "Jujutsu Kaisen Season 02", "episodes": 23,
                     "genres": ["Action", "Adventure"]}]
        return []

    with_fake_site()
    FakeClient.mode = "ok"
    FakeClient.router = router

    res = await catalog.lookup("Jujutsu Kaisen Season 2")
    check("season 2 found via padded retry", res["hit"]["title"], "Jujutsu Kaisen Season 02")
    check("asked twice (raw, then padded)", len(FakeClient.calls), 2)
    check("second query was padded", FakeClient.calls[1]["params"]["q"].lower(),
          "jujutsu kaisen season 02")

    # A season that does not exist, while other seasons do.
    def router_missing(q: str):
        if q.lower() == "jujutsu kaisen":
            return [
                {"id": 37, "title": "Jujutsu Kaisen Season 01"},
                {"id": 41, "title": "Jujutsu Kaisen Season 02"},
            ]
        return []

    with_fake_site()
    FakeClient.router = router_missing
    res = await catalog.lookup("Jujutsu Kaisen Season 5")
    check("missing season -> no hit", res["hit"], None)
    check("missing season flagged", res["missing_season"], 5)
    check("other seasons offered", len(res["others"]), 2)
    check("others are the real seasons", res["others"][0]["title"], "Jujutsu Kaisen Season 01")

    # Base title search returns season 03 when asked for season 3.
    def router_exact(q: str):
        if q.lower() == "foo":
            return [{"id": 7, "title": "Foo Season 03"}, {"id": 8, "title": "Foo Season 01"}]
        return []

    with_fake_site()
    FakeClient.router = router_exact
    res = await catalog.lookup("Foo Season 3")
    check("picked the requested season", res["hit"]["title"], "Foo Season 03")

    block = catalog.prompt_block("Jujutsu Kaisen Season 5", {
        "ok": True, "query": "Jujutsu Kaisen Season 5", "hit": None,
        "others": [catalog._shape({"id": 37, "title": "Jujutsu Kaisen Season 01"})],
        "loose": False, "missing_season": 5,
    })
    check("block says that season is missing", "Season 5" in block and "NO" in block, True)
    check("block lists the other seasons", "Jujutsu Kaisen Season 01" in block, True)
    check("block has no banner claim", "banner" in block.lower(), False)


def test_genre_buttons_and_block() -> None:
    print("\ngenre results, buttons and prompt block")

    items = [
        catalog._shape({"id": 1, "title": "Alpha", "episodes": 12, "genres": ["Action"]}),
        catalog._shape({"id": 2, "title": "Beta", "episodes": 24, "genres": ["Action"]}),
    ]
    res = {"ok": True, "genre": "Action", "items": items, "loose": []}

    rows = catalog.genre_buttons(res)
    check("one button per anime", len(rows), 2)
    check("button points at the anime", rows[0][0][1].endswith("/anime/1"), True)
    check("button label has the title", "Alpha" in rows[0][0][0], True)
    check("no items -> site button", len(catalog.genre_buttons(
        {"ok": True, "genre": "X", "items": [], "loose": []})), 1)
    check("failed lookup -> no buttons", catalog.genre_buttons({"ok": False, "items": []}), [])

    block = catalog.genre_prompt_block("Action", res)
    check("block lists the titles", "Alpha" in block and "Beta" in block, True)
    check("block gives episode counts", "12 eps" in block, True)
    check("block tells her not to paste urls", "do NOT paste" in block, True)
    check("block forbids another tag", "do NOT write another" in block, True)

    empty = {"ok": True, "genre": "Mecha", "items": [], "loose": []}
    block = catalog.genre_prompt_block("Mecha", empty)
    check("empty genre says nothing tagged", "nothing is tagged" in block, True)
    check("empty genre suggests requesting", "request" in block.lower(), True)

    failed = catalog.genre_prompt_block("Action", {"ok": False, "genre": "Action",
                                                   "items": [], "loose": []})
    check("unreachable is not 'none exist'", "could not be reached" in failed, True)
    check("unreachable forbids a verdict", "do NOT claim" in failed, True)


async def test_by_genre_filters() -> None:
    print("\nby_genre keeps only anime actually tagged with the genre")

    def router(q: str):
        return [
            {"id": 1, "title": "Action One", "genres": ["Action", "Adventure"]},
            {"id": 2, "title": "Comedy One", "genres": ["Comedy"]},
            {"id": 3, "title": "Action Two", "genres": ["action"]},
        ]

    with_fake_site()
    FakeClient.mode = "ok"
    FakeClient.router = router
    res = await catalog.by_genre("Action")
    titles = [i["title"] for i in res["items"]]
    check("only tagged anime kept", titles, ["Action One", "Action Two"])
    check("comedy dropped", "Comedy One" in titles, False)
    check("loose empty when tagged found", res["loose"], [])

    # Nothing tagged: report the loose description matches separately.
    with_fake_site()
    FakeClient.router = lambda q: [{"id": 4, "title": "Something", "genres": ["Drama"]}]
    res = await catalog.by_genre("Isekai")
    check("no tagged matches -> empty items", res["items"], [])
    check("loose kept aside", len(res["loose"]), 1)

    with_fake_site()
    FakeClient.mode = "error"
    res = await catalog.by_genre("Action")
    check("unreachable -> ok False", res["ok"], False)


def test_fallback_text() -> None:
    print("\nfallback_text: a built-in Sinhala answer when the model returns nothing")

    genre_hit = {
        "ok": True, "genre": "Romance",
        "items": [{"title": "Your Name"}, {"title": "Hyouka"}],
    }
    t = catalog.fallback_text("genre", "Romance", genre_hit)
    check("genre names the genre", "Romance" in t, True)
    check("genre gives the count", "2" in t, True)
    check("genre is Sinhala", any("\u0d80" <= ch <= "\u0dff" for ch in t), True)
    check("genre has no slang", any(w in t for w in ("බන්", "මචන්", "බං")), False)

    empty = catalog.fallback_text("genre", "Horror", {"ok": True, "genre": "Horror", "items": []})
    check("no genre matches -> says none yet", "Horror" in empty and "නැහැ" in empty, True)

    down = catalog.fallback_text("genre", "Action", {"ok": False})
    check("unreachable -> apologises, no 'none exist' claim", "බැරි" in down, True)
    check("unreachable does not say none", "නැහැ" in down, False)

    hit = catalog.fallback_text("site", "Your Name", {
        "ok": True, "hit": {"title": "Your Name", "url": "https://x/anime/1"},
    })
    check("hit names the title", "Your Name" in hit, True)
    check("hit confirms it is on the site", "ඔව්" in hit, True)

    missing = catalog.fallback_text("site", "Jujutsu Kaisen Season 5", {
        "ok": True, "hit": None, "missing_season": 5,
        "others": [{"title": "Jujutsu Kaisen Season 01"}, {"title": "Jujutsu Kaisen Season 03"}],
    })
    check("missing season says so", "නැහැ" in missing, True)
    check("missing season names the ones that exist",
          "Season 01" in missing and "Season 03" in missing, True)

    gone = catalog.fallback_text("site", "Witch Hat Atelier", {"ok": True, "hit": None})
    check("not found names the title", "Witch Hat Atelier" in gone, True)

    down_site = catalog.fallback_text("site", "Naruto", {"ok": False})
    check("site unreachable -> apologises", "බැරි" in down_site, True)

    check("never empty", all([
        genre_hit and t, empty, down, hit, missing, gone, down_site,
    ]), True)


def main() -> None:
    test_tag_parsing()
    test_ranking()
    test_shape_strips_payload()
    test_prompt_block()
    test_ensure_link()
    test_urls()
    test_buttons()
    test_strip_links()
    test_keyboard()
    test_loading_text()
    test_season_helpers()
    test_genre_buttons_and_block()
    test_fallback_text()
    asyncio.run(test_search_ok_and_cache())
    asyncio.run(test_search_failure_is_not_empty())
    asyncio.run(test_search_retries_once())
    asyncio.run(test_lookup_outcomes())
    asyncio.run(test_banner_send())
    asyncio.run(test_long_caption())
    asyncio.run(test_season_lookup())
    asyncio.run(test_by_genre_filters())

    print(f"\n{_passed} passed, {_failed} failed")
    if _failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
