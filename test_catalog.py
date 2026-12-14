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
        "description": "long sinhala synopsis that should not reach the prompt",
        "episodes": 2,
        "format": "SPECIAL",
        "seasonYear": 2023,
        "status": "FINISHED",
        "averageScore": 9.1,
        "isDub": False,
        "quality": "HD",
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

    def __init__(self, *args, **kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, params=None, headers=None):
        FakeClient.calls.append({"url": url, "params": params})
        if FakeClient.mode == "error":
            raise RuntimeError("connection refused")
        if FakeClient.mode == "empty":
            return FakeResponse({"results": []})
        return FakeResponse({"results": FakeClient.payload})


def with_fake_site():
    catalog.httpx.AsyncClient = FakeClient  # type: ignore[assignment]
    catalog.clear_cache()
    FakeClient.calls = []


# --------------------------------------------------------------------------
def test_tag_parsing() -> None:
    print("\n[[site:Title]] tag handling")

    clean, q = catalog.split_tag("[[site:Witch Hat Atelier]]")
    check("bare tag -> query", q, "Witch Hat Atelier")
    check("bare tag -> no leftover text", clean, "")

    clean, q = catalog.split_tag("ඉන්නකෝ බලන්නම් 🌸\n[[site:Jujutsu Kaisen]]")
    check("tag with text keeps the text", clean, "ඉන්නකෝ බලන්නම් 🌸")
    check("tag with text -> query", q, "Jujutsu Kaisen")

    clean, q = catalog.split_tag("[[ anime : Naruto ]]")
    check("spaces and 'anime' spelling", q, "Naruto")

    clean, q = catalog.split_tag("[[site:Naruto")
    check("unclosed tag still parsed", q, "Naruto")
    check("unclosed tag never shown", clean, "")

    clean, q = catalog.split_tag("මේකේ tag එකක් නෑ")
    check("no tag -> None", q, None)
    check("no tag -> text untouched", clean, "මේකේ tag එකක් නෑ")

    # A sticker tag must not be mistaken for a site tag.
    _, q = catalog.split_tag("හරි 😅 [[sticker:😅]]")
    check("sticker tag is not a site tag", q, None)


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
    check("description dropped", "description" in hit, False)
    check("image dropped", "bannerImage" in hit, False)
    check("episodes kept", hit["episodes"], 2)
    check("url built from id", hit["url"], f"{catalog.SITE_URL}/anime/70")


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
    check("description never leaks into prompt", "long sinhala synopsis" in block, False)
    check("episode count offered", "13 episodes" in block, True)

    block = catalog.prompt_block("Naruto", {
        "ok": True, "query": "Naruto", "hit": None, "others": [], "loose": False,
    })
    check("no case says NO", "ON THE SITE: NO" in block, True)
    check("no case gives the search link", "/search?q=Naruto" in block, True)
    check("no case gives the request page", catalog.REQUEST_URL in block, True)
    check("no case has no anime link", "/anime/" in block, False)

    block = catalog.prompt_block("Naruto", {
        "ok": False, "query": "Naruto", "hit": None, "others": [], "loose": False,
    })
    check("unreachable case admits it", "could not be reached" in block, True)
    check("unreachable case forbids a verdict", "Do NOT say whether" in block, True)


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


def main() -> None:
    test_tag_parsing()
    test_ranking()
    test_shape_strips_payload()
    test_prompt_block()
    test_ensure_link()
    test_urls()
    asyncio.run(test_search_ok_and_cache())
    asyncio.run(test_search_failure_is_not_empty())
    asyncio.run(test_lookup_outcomes())

    print(f"\n{_passed} passed, {_failed} failed")
    if _failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
