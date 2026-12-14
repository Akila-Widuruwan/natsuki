"""
Tests for subtitle delivery (subtitles.py).

    python test_subtitles.py

No network: Supabase and the catalogue are faked, so this runs anywhere. What
must stay true:

  * the right anime + episode + language is picked from the tag
  * "no subtitles yet" / "episode missing" / "could not check" stay distinct -
    never claim a subtitle is missing when the site simply could not be read
  * a found track is downloaded and named cleanly before it is sent
"""

from __future__ import annotations

import asyncio

import bot
import catalog
import config
import subtitles

_passed = 0
_failed = 0


def check(label: str, got, want) -> None:
    global _passed, _failed
    if got == want:
        _passed += 1
        print(f"  OK     {label}")
    else:
        _failed += 1
        print(f"  FAIL   {label}\n         got  {got!r}\n         want {want!r}")


# --------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------
SAMPLE_ROWS = [
    {
        "episode_number": 1,
        "subtitles": [
            {
                "url": "https://example.supabase.co/storage/v1/object/public/subtitles/9/ep1/sinhala.vtt",
                "lang": "si",
                "label": "Sinhala",
                "default": True,
                "filename": "Sinhala.vtt",
            },
            {
                "url": "https://example.supabase.co/storage/v1/object/public/subtitles/9/ep1/english.vtt",
                "lang": "en",
                "label": "English",
                "default": False,
                "filename": "English.vtt",
            },
        ],
    },
    {"episode_number": 2, "subtitles": []},
]


class FakeResp:
    def __init__(self, status: int = 200, json_data=None, content: bytes = b"") -> None:
        self.status_code = status
        self._json = json_data
        self.content = content
        self.text = content.decode("utf-8", "replace")

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


class FakeHttp:
    """Stands in for httpx.AsyncClient inside subtitles.py."""

    rows: list = SAMPLE_ROWS
    episodes_status = 200
    file_status = 200
    file_bytes = b"WEBVTT\n\n00:00.000 --> 00:01.000\nhello\n"
    calls: list = []

    def __init__(self, *args, **kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, params=None, headers=None):
        FakeHttp.calls.append({"url": url, "params": params, "headers": headers})
        if "/rest/v1/episodes" in url:
            if FakeHttp.episodes_status != 200:
                return FakeResp(FakeHttp.episodes_status)
            return FakeResp(200, json_data=FakeHttp.rows)
        if FakeHttp.file_status != 200:
            return FakeResp(FakeHttp.file_status)
        return FakeResp(200, content=FakeHttp.file_bytes)


HIT = {
    "id": 9,
    "title": "Solo Leveling",
    "url": "https://anilanka.netlify.app/anime/9",
    "image": "",
    "genres": ["Action"],
}


def with_fake_site(lookup_result=None) -> None:
    subtitles.httpx.AsyncClient = FakeHttp  # type: ignore[assignment]
    subtitles.clear_cache()
    FakeHttp.rows = SAMPLE_ROWS
    FakeHttp.episodes_status = 200
    FakeHttp.file_status = 200
    FakeHttp.file_bytes = b"WEBVTT\n\n00:00.000 --> 00:01.000\nhello\n"
    FakeHttp.calls = []
    config.SUPABASE_URL = "https://example.supabase.co"
    config.SUPABASE_ANON_KEY = "anon-key"

    async def fake_lookup(query: str) -> dict:
        if lookup_result is not None:
            return lookup_result
        if "solo leveling" in query.lower():
            return {"ok": True, "query": query, "hit": HIT, "others": [], "loose": False}
        return {"ok": True, "query": query, "hit": None, "others": [], "loose": False}

    catalog.lookup = fake_lookup  # type: ignore[assignment]


# --------------------------------------------------------------------------
def test_parse_request() -> None:
    print("\n[[sub:...]] parsing")

    r = subtitles.parse_request("Solo Leveling | S1 | E3 | Sinhala")
    check("canonical title", r.title, "Solo Leveling")
    check("canonical season", r.season, 1)
    check("canonical episode", r.episode, 3.0)
    check("canonical lang", r.lang, "si")
    check("search title includes season", r.search_title(), "Solo Leveling Season 1")

    r = subtitles.parse_request("Your Name | - | E1 | -")
    check("movie: no season", r.season, None)
    check("movie: episode", r.episode, 1.0)
    check("movie: no lang preference", r.lang, None)
    check("movie: search title is bare", r.search_title(), "Your Name")

    r = subtitles.parse_request("Jujutsu Kaisen Season 2 | E5 | English")
    check("season kept in title -> season field", r.season, 2)
    check("season stripped from title", r.title, "Jujutsu Kaisen")
    check("english -> en", r.lang, "en")
    check("episode", r.episode, 5.0)

    r = subtitles.parse_request("Solo Leveling | 3")
    check("bare number is the episode", r.episode, 3.0)
    check("bare number: no season", r.season, None)

    r = subtitles.parse_request("Solo Leveling S01E03 Sinhala")
    check("embedded S01E03 season", r.season, 1)
    check("embedded S01E03 episode", r.episode, 3.0)
    check("embedded language", r.lang, "si")
    check("embedded markers stripped from title", r.title, "Solo Leveling")

    r = subtitles.parse_request("Attack on Titan | S4 | Episode 13.5 | -")
    check("half episode parsed", r.episode, 13.5)
    check("season 4", r.season, 4)

    r = subtitles.parse_request("Solo Leveling")
    check("no episode -> None (ask the user)", r.episode, None)

    r = subtitles.parse_request("Solo Leveling | S2 | E1")
    check("season 2 in field", (r.season, r.episode, r.lang), (2, 1.0, None))


def test_pick() -> None:
    print("\ntrack selection")

    tracks = SAMPLE_ROWS[0]["subtitles"]
    picked, missing = subtitles.pick(tracks, None)
    check("no preference -> default track", picked["label"], "Sinhala")
    check("no preference -> not missing", missing, False)

    picked, missing = subtitles.pick(tracks, "en")
    check("english requested -> english", picked["label"], "English")
    check("english not flagged missing", missing, False)

    picked, missing = subtitles.pick(tracks, "si")
    check("sinhala requested -> sinhala", picked["label"], "Sinhala")

    only_si = [tracks[0]]
    picked, missing = subtitles.pick(only_si, "en")
    check("asked language absent -> falls back to default", picked["label"], "Sinhala")
    check("asked language absent -> flagged missing", missing, True)

    picked, missing = subtitles.pick([], "en")
    check("no tracks -> None", picked, None)
    check("no tracks -> not missing flag", missing, False)

    check("languages listed", subtitles.languages(tracks), ["Sinhala", "English"])


async def test_resolve_ok() -> None:
    print("\nresolve: happy path")

    with_fake_site()
    res = await subtitles.resolve("Solo Leveling | S1 | E1 | Sinhala")
    check("reason ok", res["reason"], "ok")
    check("hit found", (res["hit"] or {}).get("title"), "Solo Leveling")
    check("episode exists", res["found_episode"], True)
    check("file downloaded", res["file"] is not None, True)
    check("filename clean", res["filename"], "Solo Leveling - S01E01 - Sinhala.vtt")
    check("file bytes kept", res["file"][0][:6], b"WEBVTT")
    check("episodes query went to supabase",
          "/rest/v1/episodes" in FakeHttp.calls[0]["url"], True)
    check("anon key sent as apikey header",
          FakeHttp.calls[0]["headers"].get("apikey"), "anon-key")
    check("anime id filtered", FakeHttp.calls[0]["params"].get("anime_id"), "eq.9")
    check("download went to the track url",
          "sinhala.vtt" in FakeHttp.calls[1]["url"], True)

    buttons = subtitles.buttons_for(res)
    labels = [b[0] for row in buttons for b in row]
    check("anime page button attached", "🎬 Anime එක බලන්න" in labels, True)

    block = subtitles.prompt_block(res)
    check("block says attached", "ATTACHED" in block, True)
    check("block names the file", res["filename"] in block, True)
    check("block names the episode", "episode=1" in block, True)
    check("block mentions the other language", "English" in block, True)
    check("block forbids another tag", "do NOT write another" in block, True)

    cap = subtitles.fallback_caption(res)
    check("fallback names anime", "Solo Leveling" in cap, True)
    check("fallback names language", "Sinhala" in cap, True)
    check("fallback is Sinhala", any("\u0d80" <= ch <= "\u0dff" for ch in cap), True)


async def test_resolve_english() -> None:
    print("\nresolve: language asked")

    with_fake_site()
    res = await subtitles.resolve("Solo Leveling | S1 | E1 | English")
    check("english picked", subtitles.track_label(res["picked"]), "English")
    check("filename says English", res["filename"], "Solo Leveling - S01E01 - English.vtt")
    check("not flagged missing", res["requested_missing"], False)

    with_fake_site()
    FakeHttp.rows = [{"episode_number": 1, "subtitles": [SAMPLE_ROWS[0]["subtitles"][0]]}]
    res = await subtitles.resolve("Solo Leveling | S1 | E1 | English")
    check("english absent -> sends sinhala", subtitles.track_label(res["picked"]), "Sinhala")
    check("english absent -> flagged", res["requested_missing"], True)
    cap = subtitles.fallback_caption(res)
    check("fallback explains the missing language", "English" in cap, True)
    block = subtitles.prompt_block(res)
    check("block tells the model the language was missing", "only Sinhala exists" in block, True)


async def test_resolve_no_subs() -> None:
    print("\nresolve: episode has no subtitles")

    with_fake_site()
    res = await subtitles.resolve("Solo Leveling | S1 | E2 | -")
    check("reason no_subs", res["reason"], "no_subs")
    check("no file", res["file"], None)
    check("episode exists", res["found_episode"], True)
    labels = [b[0] for row in subtitles.buttons_for(res) for b in row]
    check("anime page button", "🎬 Anime එක බලන්න" in labels, True)
    check("request button", "📝 Request කරන්න" in labels, True)
    block = subtitles.prompt_block(res)
    check("block says no subtitles yet", "NO subtitle files yet" in block, True)
    cap = subtitles.fallback_caption(res)
    check("fallback says none yet", "නැහැ" in cap and "episode 2" in cap, True)


async def test_resolve_missing_episode() -> None:
    print("\nresolve: episode not on the site")

    with_fake_site()
    res = await subtitles.resolve("Solo Leveling | S1 | E99 | -")
    check("reason episode_missing", res["reason"], "episode_missing")
    check("available episodes reported", res["available"], [1.0, 2.0])
    block = subtitles.prompt_block(res)
    check("block says episode is not there", "episode 99 is not there" in block, True)
    check("block lists what exists", "Episodes that exist: 1, 2" in block, True)
    cap = subtitles.fallback_caption(res)
    check("fallback names the episode", "episode 99" in cap, True)


async def test_resolve_not_found() -> None:
    print("\nresolve: anime not on the site")

    with_fake_site()
    res = await subtitles.resolve("Nonexistent Anime | S1 | E1 | -")
    check("reason not_found", res["reason"], "not_found")
    labels = [b[0] for row in subtitles.buttons_for(res) for b in row]
    check("search button attached", any("search" in l.lower() for l in labels), True)
    check("request button attached", any("Request" in l for l in labels), True)
    cap = subtitles.fallback_caption(res)
    check("fallback says not on site", "නැහැ" in cap, True)


async def test_resolve_no_episode() -> None:
    print("\nresolve: episode missing from the tag")

    with_fake_site()
    res = await subtitles.resolve("Solo Leveling | S1 | -")
    check("reason no_episode", res["reason"], "no_episode")
    check("no catalogue call made", FakeHttp.calls, [])
    block = subtitles.prompt_block(res)
    check("block asks for the episode", "which episode" in block, True)
    cap = subtitles.fallback_caption(res)
    check("fallback asks which episode", "episode" in cap, True)


async def test_resolve_failures() -> None:
    print("\nresolve: failures never claim 'no subtitles'")

    with_fake_site()
    FakeHttp.episodes_status = 500
    res = await subtitles.resolve("Solo Leveling | S1 | E1 | -")
    check("supabase down -> subs_unreachable", res["reason"], "subs_unreachable")
    check("block warns not to say none", "do NOT say there are no subtitles" in subtitles.prompt_block(res), True)

    with_fake_site()
    FakeHttp.file_status = 404
    res = await subtitles.resolve("Solo Leveling | S1 | E1 | -")
    check("file missing -> download_failed", res["reason"], "download_failed")
    check("block says subtitle exists", "HAS subtitles" in subtitles.prompt_block(res), True)
    check("fallback apologises", "බැරි" in subtitles.fallback_caption(res), True)

    with_fake_site()
    FakeHttp.file_bytes = b"<!DOCTYPE html><html>404 not found</html>"
    res = await subtitles.resolve("Solo Leveling | S1 | E1 | -")
    check("200 HTML error page rejected", res["reason"], "download_failed")

    with_fake_site(lookup_result={"ok": False, "query": "x", "hit": None, "others": [], "loose": False})
    res = await subtitles.resolve("Solo Leveling | S1 | E1 | -")
    check("catalogue down -> site_down", res["reason"], "site_down")
    check("fallback apologises", "බැරි" in subtitles.fallback_caption(res), True)

    with_fake_site()
    config.SUPABASE_URL = ""
    res = await subtitles.resolve("Solo Leveling | S1 | E1 | -")
    check("not configured -> subs_unreachable", res["reason"], "subs_unreachable")


async def test_cache() -> None:
    print("\nepisode list caching")

    with_fake_site()
    await subtitles.episodes(9)
    await subtitles.episodes(9)
    rest_calls = [c for c in FakeHttp.calls if "/rest/v1/episodes" in c["url"]]
    check("second call served from cache", len(rest_calls), 1)

    subtitles.clear_cache()
    await subtitles.episodes(9)
    rest_calls = [c for c in FakeHttp.calls if "/rest/v1/episodes" in c["url"]]
    check("cache clear forces a refetch", len(rest_calls), 2)


async def test_send_document() -> None:
    print("\nsending the file through Telegram")

    class Msg:
        def __init__(self, fail: bool = False) -> None:
            self.calls: list[dict] = []
            self.fail = fail

        async def reply_document(self, **kwargs):
            if self.fail:
                raise RuntimeError("telegram refused")
            self.calls.append(kwargs)

        async def reply_text(self, text, **kwargs):
            self.calls.append({"kind": "text", "text": text})

    msg = Msg()
    ok = await bot._send_document(msg, "අන්න subtitle එක 🌸", b"WEBVTT\n", "Test.vtt")
    check("send succeeded", ok, True)
    check("one document sent", msg.calls[0]["document"].filename, "Test.vtt")
    check("caption is the reply", msg.calls[0]["caption"], "අන්න subtitle එක 🌸")

    msg = Msg(fail=True)
    ok = await bot._send_document(msg, "caption", b"WEBVTT\n", "Test.vtt")
    check("refused upload returns False", ok, False)


async def test_resolve_alt_season_title() -> None:
    print("\nresolve: site names the season differently (S01 vs Season 1)")

    alt = {
        "ok": True, "query": "Solo Leveling Season 1", "hit": None, "loose": False,
        "others": [
            {"id": 9, "title": "Solo Leveling S01", "url": "https://anilanka.netlify.app/anime/9"},
            {"id": 12, "title": "Solo leveling Season 2", "url": "https://anilanka.netlify.app/anime/12"},
        ],
    }
    with_fake_site(lookup_result=alt)
    res = await subtitles.resolve("Solo Leveling | S1 | E1 | -")
    check("S01 matched for season 1", (res["hit"] or {}).get("id"), 9)
    check("reason ok", res["reason"], "ok")

    with_fake_site(lookup_result=alt)
    res = await subtitles.resolve("Solo Leveling | S3 | E1 | -")
    check("season 3 absent -> not_found", res["reason"], "not_found")

    check("title season from S01", subtitles.title_season("Solo Leveling S01"), 1)
    check("title season from Season 02", subtitles.title_season("Jujutsu Kaisen Season 02"), 2)
    check("no marker -> None", subtitles.title_season("Death Note"), None)


def test_tag_parsing() -> None:
    print("\n[[sub:...]] tag extraction")

    clean, req = catalog.split_request("[[sub:Solo Leveling | S1 | E3 | Sinhala]]")
    check("kind is sub", req.kind, "sub")
    check("value kept verbatim", req.value, "Solo Leveling | S1 | E3 | Sinhala")
    check("tag removed from text", clean, "")

    clean, req = catalog.split_request("හරි මම බලන්නම් [[sub:Jujutsu Kaisen | S2 | E4 | English]]")
    check("text before tag kept", clean, "හරි මම බලන්නම්")
    check("value with season", req.value, "Jujutsu Kaisen | S2 | E4 | English")

    clean, req = catalog.split_request("[[sub:Unclosed tag | S1 | E1")
    check("unclosed tag still caught", req is not None, True)
    check("unclosed tag removed", clean, "")

    clean, req = catalog.split_request("[[genre:Action]]")
    check("genre still works", req.kind, "genre")


def main() -> None:
    test_parse_request()
    test_pick()
    asyncio.run(test_resolve_ok())
    asyncio.run(test_resolve_english())
    asyncio.run(test_resolve_no_subs())
    asyncio.run(test_resolve_missing_episode())
    asyncio.run(test_resolve_not_found())
    asyncio.run(test_resolve_alt_season_title())
    asyncio.run(test_resolve_no_episode())
    asyncio.run(test_resolve_failures())
    asyncio.run(test_cache())
    asyncio.run(test_send_document())
    test_tag_parsing()

    print(f"\n{_passed} passed, {_failed} failed")
    if _failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
