"""
Tests for the subtitle channel index (subtitles.py) and its bot wiring.

    python test_subtitles.py

No network and no AI: the channel index is a temp SQLite file, and the bot
integration test fakes gemini.generate. Covers the tag parser, filename/caption
marker parsing, album caption propagation, single/batch/album search, every
"not found" reason, prompt/fallback/buttons, channel-post indexing, PM
forward backfill, /subs, /scan (channel re-scan via forward probing), and the
full _answer flow sending a document.
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from telegram.error import BadRequest, RetryAfter

import bot
import catalog
import config
import persona
import subtitles

SUB_CHAT = -1005698953558
MAIN_GROUP = -1004345825954
ADMIN = 1940743417
RANDOM_USER = 555000111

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


class Patch:
    def __init__(self, **kwargs) -> None:
        self.new = kwargs
        self.old: dict[str, object] = {}

    def __enter__(self):
        for key, value in self.new.items():
            self.old[key] = getattr(config, key)
            setattr(config, key, value)
        return self

    def __exit__(self, *_exc):
        for key, value in self.old.items():
            setattr(config, key, value)
        return False


class TempIndex:
    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = subtitles.DB_PATH
        self._old_username = config.SUBTITLE_CHAT_USERNAME
        subtitles.close()
        subtitles.DB_PATH = Path(self._tmp.name) / "subs.db"
        config.SUBTITLE_CHAT_USERNAME = "AniLankaSub"
        bot._backfill_seen.clear()
        bot._scan_running = False
        return self

    def __exit__(self, *_exc):
        subtitles.close()
        subtitles.DB_PATH = self._old
        config.SUBTITLE_CHAT_USERNAME = self._old_username
        bot._backfill_seen.clear()
        bot._scan_running = False
        self._tmp.cleanup()
        return False


def add(msg_id, file_name, caption="", album=None, date=0, file_id=None):
    subtitles.index_post(
        message_id=msg_id,
        file_id=file_id or f"FILE{msg_id}",
        file_name=file_name,
        mime_type="application/x-subrip",
        file_size=100,
        caption=caption,
        date=date,
        album_id=album,
        chat_id=SUB_CHAT,
    )


def seed_solo():
    add(101, "Solo Leveling S01E03.srt", "Solo Leveling S01E03 | Sinhala Subtitles", date=1000)
    add(102, "Solo Leveling S01E04.srt", "Solo Leveling S01E04 | Sinhala Subtitles", date=1100)
    add(103, "Solo Leveling S02E03.srt", "Solo Leveling Season 2 Episode 3", date=1200)


# --------------------------------------------------------------------------
# Pure parsing
# --------------------------------------------------------------------------
def test_parse_request() -> None:
    print("\nparse_request")
    r = subtitles.parse_request("Solo Leveling | S1 | E3 | Sinhala")
    check("canonical title", r.title, "Solo Leveling")
    check("canonical season", r.season, 1)
    check("canonical episode", r.episode, 3)
    check("canonical language", r.lang, "si")

    r = subtitles.parse_request("Jujutsu Kaisen Season 2 | E5 | English")
    check("season from title field", r.season, 2)
    check("season stripped from title", r.title, "Jujutsu Kaisen")
    check("episode field", r.episode, 5)
    check("english language", r.lang, "en")

    r = subtitles.parse_request("Your Name | - | E1 | -")
    check("placeholders ignored: title", r.title, "Your Name")
    check("placeholders ignored: season", r.season, None)
    check("placeholders ignored: episode", r.episode, 1)
    check("placeholders ignored: lang", r.lang, None)

    r = subtitles.parse_request("Solo Leveling | 3")
    check("bare number is the episode", r.episode, 3)
    check("bare number: season none", r.season, None)

    r = subtitles.parse_request("Solo Leveling S01E03 Sinhala")
    check("inline SxxExx season", r.season, 1)
    check("inline SxxExx episode", r.episode, 3)
    check("inline language", r.lang, "si")
    check("inline markers stripped", r.title, "Solo Leveling")

    r = subtitles.parse_request("Demon Slayer | - | - | -")
    check("title only", (r.title, r.season, r.episode, r.lang), ("Demon Slayer", None, None, None))

    r = subtitles.parse_request("")
    check("empty value", r.title, "")


def test_looks_like_request() -> None:
    print("\nsubtitle intent hint")
    for text in (
        "Solo Leveling episode 3 subtitle ekak denna",
        "Jujutsu Kaisen season 2 episode 5 english subtitles thiyenawada",
        "mata Demon Slayer subs one",
        "Solo Leveling S01E03 srt",
        "මට Demon Slayer subtitle ඕන",
        "මට Solo Leveling එකේ උපසිරැසි ඕන",
        "Demon Slayer එකේ උපසිරැසි තියෙනවද",
        "subtitle ekak denna",
    ):
        check(f"hint yes: {text[:24]}", subtitles.looks_like_request(text), True)
    for text in (
        "Solo Leveling site eke thiyenawada",
        "Subaru ගැන කියන්න",
        "subscribe karanna one",
        "Demon Slayer episode 3 ගැන කියන්න",
        "action anime mokada site eke thiyenne",
        "",
    ):
        check(f"hint no: {text[:24]}", subtitles.looks_like_request(text), False)


def test_extract_title_and_value() -> None:
    print("\ntitle extraction + value building (no AI)")
    cases = {
        "Solo Leveling episode 3 subtitle ekak denna": "Solo Leveling",
        "Jujutsu Kaisen season 2 episode 5 english subtitles thiyenawada": "Jujutsu Kaisen",
        "මට Demon Slayer subtitle ඕන": "Demon Slayer",
        "Demon Slayer S01E03 Sinhala subs": "Demon Slayer",
        "Re:Zero kara Hajimeru Isekai Seikatsu episode 3 subs": "Re:Zero kara Hajimeru Isekai Seikatsu",
        "please send me the Frieren subs": "Frieren",
        "86 Eighty-Six subs": "Eighty-Six",
        "මට ඒ anime එකේ උපසිරැසි ඕන": "",
    }
    for prompt, want in cases.items():
        check(f"title: {prompt[:26]}", subtitles.extract_title(prompt), want)

    check(
        "value: ep only",
        subtitles.build_value("Solo Leveling", "Solo Leveling episode 3 subtitle ekak denna"),
        "Solo Leveling | - | E3 | -",
    )
    check(
        "value: season+ep+lang",
        subtitles.build_value(
            "Jujutsu Kaisen", "Jujutsu Kaisen season 2 episode 5 english subtitles"
        ),
        "Jujutsu Kaisen | S2 | E5 | English",
    )
    check(
        "value: sinhala script lang",
        subtitles.build_value("Demon Slayer", "Demon Slayer එකේ සිංහල උපසිරැසි ඕන"),
        "Demon Slayer | - | - | Sinhala",
    )
    check(
        "value round-trips through parse_request",
        subtitles.parse_request(
            subtitles.build_value("Solo Leveling", "Solo Leveling season 2 ep 5 sinhala subs")
        ),
        subtitles.SubRequest("Solo Leveling", 2, 5, "si"),
    )
    check(
        "classify prompt asks for the tag",
        "[[sub:Title | S<season> | E<episode> | <language>]]" in subtitles.CLASSIFY_PROMPT,
        True,
    )


def test_parse_markers() -> None:
    print("\nparse_markers")
    cases = [
        ("Solo Leveling S01E03 1080p", (1, 3)),
        ("Solo.Leveling.S02E05.WEB-DL.srt", (2, 5)),
        ("Jujutsu Kaisen Season 2 - Episode 05 [Sinhala]", (2, 5)),
        ("Solo Leveling S01 Complete Batch", (1, None)),
        ("Demon Slayer - EP 07.srt", (None, 7)),
        ("Solo Leveling Season 2", (2, None)),
        ("no markers here", (None, None)),
        ("S01 E04", (1, 4)),
    ]
    for text, want in cases:
        check(f"{text!r} -> {want}", subtitles.parse_markers(text), want)


def test_post_link() -> None:
    print("\npost links")
    with Patch(SUBTITLE_CHAT_ID=SUB_CHAT, SUBTITLE_CHAT_USERNAME="AniLankaSub"):
        check("public channel link", subtitles.post_link(123, SUB_CHAT),
              "https://t.me/AniLankaSub/123")
        check("default chat used", subtitles.post_link(55),
              "https://t.me/AniLankaSub/55")
        check("other chat falls back to c/ form", subtitles.post_link(9, MAIN_GROUP),
              "https://t.me/c/4345825954/9")
    with Patch(SUBTITLE_CHAT_ID=SUB_CHAT, SUBTITLE_CHAT_USERNAME=""):
        check("private channel link without username", subtitles.post_link(123, SUB_CHAT),
              "https://t.me/c/5698953558/123")


def test_tag_parsing() -> None:
    print("\n[[sub:...]] tag parsing")
    clean, req = catalog.split_request("[[sub:Solo Leveling | S1 | E3 | Sinhala]]")
    check("tag kind", req.kind, "sub")
    check("tag value", req.value, "Solo Leveling | S1 | E3 | Sinhala")
    check("tag stripped", clean, "")

    clean, req = catalog.split_request("ඉන්නකෝ බලන්නම්\n[[sub:Jujutsu Kaisen | S2 | E5 | English]]")
    check("text before tag kept", clean, "ඉන්නකෝ බලන්නම්")
    check("second tag value", req.value, "Jujutsu Kaisen | S2 | E5 | English")

    clean, req = catalog.split_request("[[sub:Solo Leveling")
    check("unclosed sub tag still parsed", req.value, "Solo Leveling")
    check("unclosed sub tag never shown", clean, "")

    _, req = catalog.split_request("[[site:Naruto]]")
    check("site tag still works", req.kind, "site")


# --------------------------------------------------------------------------
# Index + search
# --------------------------------------------------------------------------
def test_index_and_stats() -> None:
    print("\nindex + stats")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT):
        add(1, "Solo Leveling S01E01.srt", "Solo Leveling S01E01")
        add(2, "Solo Leveling S01E02.srt", "Solo Leveling S01E02")
        st = subtitles.stats()
        check("two posts", st["albums"], 2)
        check("two files", st["count"], 2)

        # same message re-indexed (edited post) must not duplicate
        add(1, "Solo Leveling S01E01.vtt", "Solo Leveling S01E01 Sinhala")
        st = subtitles.stats()
        check("re-index does not duplicate", st["count"], 2)

        # album: caption on one item is copied to the whole album
        add(20, "Solo Leveling S02E01.srt", "", album="g1")
        add(21, "Solo Leveling S02E02.srt", "Solo Leveling Season 2 Batch", album="g1")
        add(22, "Solo Leveling S02E03.srt", "", album="g1")
        albums = {a["album_id"]: a for a in subtitles._album_list(SUB_CHAT)}
        check("album has 3 files", len(albums["g1"]["files"]), 3)
        check("caption propagated to album",
              albums["g1"]["caption"], "Solo Leveling Season 2 Batch")
        check("album seasons parsed", albums["g1"]["seasons"], {2})
        check("album episodes parsed", albums["g1"]["episodes"], {1, 2, 3})

        check("clear empties", subtitles.clear(), 5)
        check("empty after clear", subtitles.stats()["count"], 0)


def test_resolve_single() -> None:
    print("\nresolve: single episode files")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT):
        seed_solo()
        r = subtitles.resolve("Solo Leveling | S1 | E3 | Sinhala")
        check("single ok reason", r["reason"], "ok")
        check("picked S01E03", r["files"][0]["file_name"], "Solo Leveling S01E03.srt")
        check("picked file id", r["files"][0]["file_id"], "FILE101")
        check("channel link points at the post", r["link"],
              "https://t.me/AniLankaSub/101")
        check("only one file", len(r["files"]), 1)

        r = subtitles.resolve("Solo Leveling | S2 | E3 | Sinhala")
        check("season 2 picks S02E03", r["files"][0]["file_id"], "FILE103")

        r = subtitles.resolve("Solo Leveling | S1 | E5 | Sinhala")
        check("missing episode -> not_found", r["reason"], "not_found")

        r = subtitles.resolve("Solo Leveling | S3 | E3 | Sinhala")
        check("wrong season -> not_found", r["reason"], "not_found")

        r = subtitles.resolve("Solo Leveling | S1 | E3 | English")
        check("missing language still returns the file", r["reason"], "ok")
        check("falls back to the Sinhala file", r["files"][0]["file_id"], "FILE101")


def test_resolve_batch_and_album() -> None:
    print("\nresolve: batches and multi-file albums")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT):
        seed_solo()
        # complete zip: no per-episode markers
        add(201, "Solo Leveling S01 Complete.zip",
            "Solo Leveling Season 1 Complete Batch Sinhala Subtitles", date=2000)

        r = subtitles.resolve("Solo Leveling | S1 | E2 | Sinhala")
        check("batch accepted for a missing episode", r["reason"], "ok")
        check("batch zip returned", r["files"][0]["file_name"], "Solo Leveling S01 Complete.zip")

        r = subtitles.resolve("Solo Leveling | S2 | E2 | Sinhala")
        check("batch rejected for wrong season", r["reason"], "not_found")

        r = subtitles.resolve("Solo Leveling | - | - | -")
        check("no episode finds the batch", r["reason"], "ok")
        check("batch returned when no episode asked",
              r["files"][0]["file_name"], "Solo Leveling S01 Complete.zip")

        # an anime that only has single episodes: asking without episode -> ask which
        add(301, "Demon Slayer S01E01.srt", "Demon Slayer S01E01", date=100)
        r = subtitles.resolve("Demon Slayer | - | - | -")
        check("single episodes only -> no_episode", r["reason"], "no_episode")

        # album of separate episode files
        add(401, "Frieren S01E01.srt", "Frieren Season 1 Sinhala Subtitles", album="g2")
        add(402, "Frieren S01E02.srt", "", album="g2")
        add(403, "Frieren S01E03.srt", "", album="g2")
        add(404, "Frieren S01E04.srt", "", album="g2")

        r = subtitles.resolve("Frieren | S1 | E3 | Sinhala")
        check("album episode 3 found", r["reason"], "ok")
        check("only the matching file is sent", len(r["files"]), 1)
        check("matching album file", r["files"][0]["file_name"], "Frieren S01E03.srt")
        check("link points at that file's message", r["link"],
              "https://t.me/AniLankaSub/403")

        r = subtitles.resolve("Frieren | - | - | -")
        check("album counts as a batch", r["reason"], "ok")
        check("whole album sent", len(r["files"]), 4)

        r = subtitles.resolve("Frieren | S1 | E9 | Sinhala")
        check("episode missing from album", r["reason"], "not_found")


def test_resolve_edges() -> None:
    print("\nresolve: empty / not found / disabled")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT):
        r = subtitles.resolve("Solo Leveling | S1 | E1 | Sinhala")
        check("empty index reason", r["reason"], "empty_index")
        check("empty index total", r["total"], 0)

        add(1, "Solo Traveling S01E01.srt", "Solo Traveling S01E01")
        r = subtitles.resolve("Solo Leveling | S1 | E1 | Sinhala")
        check("partial title match rejected", r["reason"], "not_found")

        r = subtitles.resolve("")
        check("empty title -> no_title", r["reason"], "no_title")
        check("no_title prompt asks which anime",
              "which anime" in subtitles.prompt_block(r), True)
        check("no_title fallback asks", "anime" in subtitles.fallback_caption(r), True)

    with TempIndex(), Patch(SUBTITLE_CHAT_ID=0):
        r = subtitles.resolve("Solo Leveling | S1 | E1")
        check("disabled when chat id is 0", r["reason"], "disabled")


def test_prompt_fallback_buttons() -> None:
    print("\nprompt block / fallback / buttons")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT):
        seed_solo()
        ok = subtitles.resolve("Solo Leveling | S1 | E3 | Sinhala")
        block = subtitles.prompt_block(ok)
        check("prompt says FOUND", "FOUND in the subtitle channel" in block, True)
        check("prompt says attached", "ATTACHED" in block, True)
        check("prompt names the file", "Solo Leveling S01E03.srt" in block, True)
        check("prompt forbids another tag", "do NOT write another" in block, True)
        cap = subtitles.fallback_caption(ok)
        check("fallback names episode", "episode 3" in cap, True)
        check("fallback is sinhala", "subtitle" in cap, True)
        btns = subtitles.buttons_for(ok)
        check("ok has channel button", btns[0][0][0], "📢 Channel post")
        check("button is the post link", btns[0][0][1], "https://t.me/AniLankaSub/101")

        nf = subtitles.resolve("Solo Leveling | S1 | E9 | Sinhala")
        check("not_found prompt", "NOT FOUND" in subtitles.prompt_block(nf), True)
        check("not_found fallback mentions title",
              "Solo Leveling" in subtitles.fallback_caption(nf), True)
        check("not_found has no button", subtitles.buttons_for(nf), [])

        add(301, "Demon Slayer S01E01.srt", "Demon Slayer S01E01")
        ne = subtitles.resolve("Demon Slayer | - | - | -")
        check("no_episode reason", ne["reason"], "no_episode")
        check("no_episode prompt asks which", "which episode" in subtitles.prompt_block(ne), True)
        check("no_episode fallback asks", "episode" in subtitles.fallback_caption(ne), True)

    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT):
        em = subtitles.resolve("Solo Leveling | S1 | E1")
        check("empty prompt", "empty" in subtitles.prompt_block(em).lower(), True)
        check("empty fallback", bool(subtitles.fallback_caption(em)), True)


# --------------------------------------------------------------------------
# Bot wiring
# --------------------------------------------------------------------------
class FakeDoc:
    def __init__(self, file_id="FILE1", file_name="Solo Leveling S01E01.srt",
                 file_size=100, mime_type="application/x-subrip") -> None:
        self.file_id = file_id
        self.file_name = file_name
        self.file_size = file_size
        self.mime_type = mime_type


class FakeChat:
    def __init__(self, chat_id: int, kind: str = "channel") -> None:
        self.id = chat_id
        self.type = kind
        self.title = "Sinhala Subtitles Completed"
        self.actions: list[str] = []

    async def send_action(self, action, *_a, **_k) -> None:
        self.actions.append(str(action))


class FakeUser:
    def __init__(self, uid: int = ADMIN) -> None:
        self.id = uid
        self.first_name = "Admin"


class FakeOrigin:
    def __init__(self, chat_id: int, message_id: int) -> None:
        self.chat = FakeChat(chat_id, "channel")
        self.message_id = message_id


class _Sent:
    def __init__(self, out: list, text: str) -> None:
        self._out = out
        self._out.append(text)

    async def edit_text(self, text: str, **_kwargs) -> None:
        if self._out:
            self._out[-1] = text

    async def delete(self) -> None:
        if self._out:
            self._out.pop()


class FakeMessage:
    def __init__(self, chat: FakeChat) -> None:
        self.chat = chat
        self.texts: list[str] = []
        self.documents: list[dict] = []
        self.groups: list[dict] = []
        self.stickers: list[str] = []
        self.reply_to_message = None
        self.document = None
        self.photo = None
        self.caption = ""
        self.entities = []
        self.message_id = 1
        self.media_group_id = None
        self.date = None
        self.forward_origin = None

    async def reply_text(self, text: str, **kwargs):
        return _Sent(self.texts, text)

    async def reply_document(self, document=None, **kwargs):
        self.documents.append({"document": document, "kwargs": kwargs})
        return self

    async def reply_media_group(self, media=None, **kwargs):
        self.groups.append({"media": media, "kwargs": kwargs})
        return [self]

    async def reply_sticker(self, file_id, **_kwargs):
        self.stickers.append(file_id)
        return self

    async def delete(self) -> None:
        pass


class FakeUpdate:
    def __init__(self, msg: FakeMessage, chat: FakeChat | None = None,
                 user: FakeUser | None = None) -> None:
        self.effective_message = msg
        self.effective_chat = chat or msg.chat
        self.effective_user = user or FakeUser()


class FakeContext:
    def __init__(self, args=None) -> None:
        self.args = args or []
        self.bot = None


def test_channel_post_indexing() -> None:
    print("\nchannel_post indexing")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT):
        chat = FakeChat(SUB_CHAT, "channel")
        msg = FakeMessage(chat)
        msg.message_id = 555
        msg.document = FakeDoc("F555", "Solo Leveling S01E01.srt")
        msg.caption = "Solo Leveling S01E01 Sinhala"
        asyncio.run(bot.on_channel_post(FakeUpdate(msg, chat), FakeContext()))
        check("channel post indexed", subtitles.stats()["count"], 1)

        # a post in another channel is ignored
        other = FakeChat(-1009999999999, "channel")
        omsg = FakeMessage(other)
        omsg.message_id = 1
        omsg.document = FakeDoc("F1", "x.srt")
        asyncio.run(bot.on_channel_post(FakeUpdate(omsg, other), FakeContext()))
        check("other channel ignored", subtitles.stats()["count"], 1)

        # text-only post is ignored
        tmsg = FakeMessage(chat)
        tmsg.message_id = 556
        asyncio.run(bot.on_channel_post(FakeUpdate(tmsg, chat), FakeContext()))
        check("text-only post ignored", subtitles.stats()["count"], 1)


def test_pm_forward_backfill() -> None:
    print("\nPM forward backfill")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}):
        chat = FakeChat(ADMIN, "private")
        msg = FakeMessage(chat)
        msg.document = FakeDoc("F900", "Solo Leveling S01E09.srt")
        msg.caption = "Solo Leveling S01E09 Sinhala"
        msg.forward_origin = FakeOrigin(SUB_CHAT, 900)
        asyncio.run(bot.on_pm_media(FakeUpdate(msg, chat), FakeContext()))
        check("forwarded post indexed", subtitles.stats()["count"], 1)
        check("original message id kept",
              subtitles.resolve("Solo Leveling | S1 | E9")["files"][0]["message_id"], 900)
        check("progress reply sent", "Indexing subtitle posts" in msg.texts[0], True)
        check("only the progress reply was sent", len(msg.texts), 1)

        # a forward from some other channel is not indexed as a subtitle
        msg2 = FakeMessage(chat)
        msg2.document = FakeDoc("F901", "random.srt")
        msg2.forward_origin = FakeOrigin(-1007777777777, 5)
        asyncio.run(bot.on_pm_media(FakeUpdate(msg2, chat), FakeContext()))
        check("other channel forward not indexed", subtitles.stats()["count"], 1)

        # a plain document sent in PM (not a channel forward) is ignored: the
        # old rename tools are gone, so nothing answers PM files any more.
        msg3 = FakeMessage(chat)
        msg3.document = FakeDoc("F902", "plain.srt")
        asyncio.run(bot.on_pm_media(FakeUpdate(msg3, chat), FakeContext()))
        check("plain PM document gets no reply", msg3.texts, [])
        check("plain PM document not indexed", subtitles.stats()["count"], 1)


def test_subs_command() -> None:
    print("\n/subs command")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}):
        add(1, "Solo Leveling S01E01.srt", "Solo Leveling S01E01")
        msg = FakeMessage(FakeChat(ADMIN, "private"))
        asyncio.run(bot.cmd_subs(FakeUpdate(msg), FakeContext()))
        text = msg.texts[0]
        check("shows index header", "Subtitle index" in text, True)
        check("shows channel", str(SUB_CHAT) in text, True)
        check("shows file count", "files: 1" in text, True)
        check("explains backfill", "forward" in text.lower(), True)
        check("mentions /scan", "/scan" in text, True)

        subtitles.set_cursor(7)
        msg2 = FakeMessage(FakeChat(ADMIN, "private"))
        asyncio.run(bot.cmd_subs(FakeUpdate(msg2), FakeContext()))
        check("shows scan cursor", "scan cursor: #7" in msg2.texts[0], True)

        # ignored in a group
        gmsg = FakeMessage(FakeChat(MAIN_GROUP, "supergroup"))
        asyncio.run(bot.cmd_subs(FakeUpdate(gmsg, gmsg.chat), FakeContext()))
        check("ignored in group", gmsg.texts, [])


# --------------------------------------------------------------------------
# /scan - re-reading the channel after downtime
# --------------------------------------------------------------------------
class FakeSent:
    """The message Telegram returns for a forwardMessage call."""

    def __init__(self, message_id: int, entry: dict) -> None:
        self.message_id = message_id
        self.document = entry.get("document")
        self.caption = entry.get("caption")
        self.date = entry.get("date")
        self.forward_origin = FakeOrigin(SUB_CHAT, entry.get("origin_id", 0))


class FakeBot:
    """
    Stands in for context.bot: a fake channel keyed by message id.

    forward_message() mirrors Telegram: missing ids raise
    BadRequest("Message to forward not found"); existing posts come back with
    the document / caption / date.
    """

    def __init__(self, channel: dict[int, dict], fail_once: dict[int, Exception] | None = None) -> None:
        self.channel = channel
        self.fail_once = dict(fail_once or {})
        self.forwards: list[int] = []
        self.deleted: list[int] = []
        self._next = 5000

    async def forward_message(self, chat_id=None, from_chat_id=None, message_id=None, **_kwargs):
        self.forwards.append(message_id)
        if message_id in self.fail_once:
            raise self.fail_once.pop(message_id)
        entry = self.channel.get(message_id)
        if entry is None:
            raise BadRequest("Message to forward not found")
        if entry.get("unforwardable"):
            raise BadRequest("Bad Request: the message can't be forwarded")
        self._next += 1
        return FakeSent(self._next, entry)

    async def delete_message(self, chat_id=None, message_id=None):
        self.deleted.append(message_id)
        return True


class NoPause:
    """Make the scan's between-request sleep a no-op."""

    def __enter__(self):
        self._old = bot._pause

        async def _noop(_seconds: float) -> None:
            return None

        bot._pause = _noop
        return self

    def __exit__(self, *_exc):
        bot._pause = self._old
        return False


def _doc_entry(name: str, caption: str = "", date: int = 1000, file_id: str | None = None) -> dict:
    return {
        "document": FakeDoc(file_id or f"F-{name}", name),
        "caption": caption,
        "date": date,
    }


def test_cursor_and_ids() -> None:
    print("\ncursor + message id helpers")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT):
        check("fresh cursor is 0", subtitles.get_cursor(), 0)
        add(5, "A S01E01.srt")
        add(9, "A S01E02.srt")
        check("message_ids lists the index", subtitles.message_ids(), {5, 9})
        subtitles.set_cursor(9)
        check("cursor round-trips", subtitles.get_cursor(), 9)
        subtitles.set_cursor(3)
        check("cursor can move back", subtitles.get_cursor(), 3)
        subtitles.clear()
        check("clear resets the cursor", subtitles.get_cursor(), 0)


def test_scan_channel() -> None:
    print("\n_scan_channel: forward probing + album rebuild")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}), NoPause():
        channel = {
            2: {"document": None, "caption": "welcome post", "date": 90},
            3: _doc_entry("86 Eighty-Six Part 2 Sinhala.zip", "@AniLankaMain", 100),
            5: _doc_entry("Attack On Titan S01 Sinhala.zip", "Attack on Titan Series ✅", 200),
            6: _doc_entry("Attack On Titan S02 Sinhala.zip", "", 201),
            7: _doc_entry("Attack On Titan S03 Sinhala.zip", "", 202),
        }
        api = FakeBot(channel)
        res = asyncio.run(bot._scan_channel(api, ADMIN, None, 1))

        check("4 files indexed", res["new_files"], 4)
        check("2 posts (one single + one album)", res["new_posts"], 2)
        check("no error", res["error"], "")
        check("cursor at last real post", subtitles.get_cursor(), 7)
        check("text post forwarded but not indexed", 2 in api.forwards, True)
        check("indexed docs", subtitles.message_ids(), {3, 5, 6, 7})
        check("every forwarded message deleted", len(api.deleted), 5)
        check("scan flag cleared", bot._scan_running, False)

        albums = {a["album_id"]: a for a in subtitles._album_list(SUB_CHAT)}
        check("single post is its own album", "m3" in albums, True)
        check("album rebuilt from consecutive posts", "m5" in albums, True)
        check("album has 3 files", len(albums["m5"]["files"]), 3)
        check("album caption kept", albums["m5"]["caption"], "Attack on Titan Series ✅")

        r = subtitles.resolve("Attack on Titan | - | - | -")
        check("scanned album is searchable", r["reason"], "ok")
        check("whole album returned", len(r["files"]), 3)
        check("channel link uses the public username", r["link"],
              "https://t.me/AniLankaSub/5")

        # incremental: nothing new, cursor is the start point
        api2 = FakeBot(channel)
        res2 = asyncio.run(bot._scan_channel(api2, ADMIN, None, subtitles.get_cursor() + 1))
        check("second scan finds nothing", res2["new_files"], 0)
        check("second scan starts after the cursor", api2.forwards[0], 8)
        check("cursor unchanged", subtitles.get_cursor(), 7)

        # a post uploaded while the bot was down is picked up
        channel[8] = _doc_entry("Solo Leveling S01E03.srt", "Solo Leveling S01E03", 300)
        api3 = FakeBot(channel)
        res3 = asyncio.run(bot._scan_channel(api3, ADMIN, None, subtitles.get_cursor() + 1))
        check("new post found", res3["new_files"], 1)
        check("new post indexed", subtitles.message_ids(), {3, 5, 6, 7, 8})
        check("cursor moved", subtitles.get_cursor(), 8)
        r2 = subtitles.resolve("Solo Leveling | S1 | E3")
        check("new post searchable", r2["reason"], "ok")
        check("new post link", r2["link"], "https://t.me/AniLankaSub/8")


def test_scan_edges() -> None:
    print("\n_scan_channel: skips indexed ids, flood retry, errors, full scan")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}), NoPause():
        # ids already in the index are not forwarded again
        add(5, "Old S01E01.srt")
        add(6, "Old S01E02.srt")
        channel = {
            5: _doc_entry("Old S01E01.srt"),
            6: _doc_entry("Old S01E02.srt"),
            7: _doc_entry("New S01E01.srt", "New S01E01", 500),
        }
        api = FakeBot(channel)
        res = asyncio.run(bot._scan_channel(api, ADMIN, None, 1))
        check("only the unseen post indexed", res["new_files"], 1)
        check("indexed ids not forwarded", (5 in api.forwards or 6 in api.forwards), False)
        check("unseen id forwarded", 7 in api.forwards, True)
        check("index now has 3 files", subtitles.stats()["count"], 3)

    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}), NoPause():
        # flood wait on one id is retried, not skipped
        channel = {3: _doc_entry("Solo Leveling S01E01.srt", "Solo Leveling S01E01", 100)}
        api = FakeBot(channel, fail_once={3: RetryAfter(0)})
        res = asyncio.run(bot._scan_channel(api, ADMIN, None, 1))
        check("retry after flood wait", res["new_files"], 1)
        check("same id retried", api.forwards.count(3), 2)

    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}), NoPause():
        # a real error (bad channel / rights) stops the scan instead of being
        # mistaken for "end of channel"
        class BrokenBot(FakeBot):
            async def forward_message(self, **kwargs):
                raise BadRequest("Chat not found")

        res = asyncio.run(bot._scan_channel(BrokenBot({}), ADMIN, None, 1))
        check("error reported", res["error"], "Chat not found")
        check("nothing indexed", res["new_files"], 0)
        check("checked stops at once", res["checked"], 0)

    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}), NoPause():
        # service messages at the top of the channel ("channel created",
        # "photo changed") exist as ids but cannot be forwarded: skip them
        # instead of stopping the scan (this is what broke the first /scan)
        channel = {
            1: {"document": None, "caption": "", "date": 10, "unforwardable": True},
            2: {"document": None, "caption": "", "date": 11, "unforwardable": True},
            3: _doc_entry("Solo Leveling S01E01.srt", "Solo Leveling S01E01", 100),
        }
        api = FakeBot(channel)
        res = asyncio.run(bot._scan_channel(api, ADMIN, None, 1))
        check("unforwardable post is not an error", res["error"], "")
        check("scan continues after service posts", res["new_files"], 1)
        check("skipped counted", res["skipped"], 2)
        check("post after service messages indexed", subtitles.message_ids(), {3})
        check("cursor at the real post", subtitles.get_cursor(), 3)

    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}), NoPause():
        # /scan all starts from message 1 even when the cursor is far ahead
        channel = {2: _doc_entry("Old S01E01.srt", "Old S01E01", 100)}
        subtitles.set_cursor(50)
        ctx = FakeContext(args=["all"])
        ctx.bot = FakeBot(channel)
        msg = FakeMessage(FakeChat(ADMIN, "private"))
        asyncio.run(bot.cmd_scan(FakeUpdate(msg), ctx))
        text = msg.texts[0]
        check("full scan status", "Scan done" in text, True)
        check("full scan started at #1", "#1–" in text, True)
        check("full scan found the old post", subtitles.message_ids(), {2})
        check("full scan moved the cursor back to real end", subtitles.get_cursor(), 2)


def test_scan_command() -> None:
    print("\n/scan command")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}), NoPause():
        channel = {
            1: _doc_entry("Solo Leveling S01E01.srt", "Solo Leveling S01E01", 100),
            2: _doc_entry("Solo Leveling S01E02.srt", "Solo Leveling S01E02", 101),
        }
        ctx = FakeContext()
        ctx.bot = FakeBot(channel)
        msg = FakeMessage(FakeChat(ADMIN, "private"))
        asyncio.run(bot.cmd_scan(FakeUpdate(msg), ctx))
        text = msg.texts[-1]
        check("scan done reported", "Scan done" in text, True)
        check("new files reported", "2 file(s)" in text, True)
        check("index line reported", "index: 2 posts / 2 files" in text, True)
        check("progress message replaced", len(msg.texts), 1)
        check("files indexed", subtitles.message_ids(), {1, 2})
        check("scan flag cleared", bot._scan_running, False)

        # second run with nothing new says so
        ctx2 = FakeContext()
        ctx2.bot = FakeBot(channel)
        msg2 = FakeMessage(FakeChat(ADMIN, "private"))
        asyncio.run(bot.cmd_scan(FakeUpdate(msg2), ctx2))
        check("nothing new reported", "nothing new" in msg2.texts[-1], True)

        # a scan already running is not started twice
        bot._scan_running = True
        msg3 = FakeMessage(FakeChat(ADMIN, "private"))
        asyncio.run(bot.cmd_scan(FakeUpdate(msg3), FakeContext()))
        check("already running message", "already running" in msg3.texts[0], True)
        bot._scan_running = False

        # ignored in a group and for non-admins
        gmsg = FakeMessage(FakeChat(MAIN_GROUP, "supergroup"))
        asyncio.run(bot.cmd_scan(FakeUpdate(gmsg, gmsg.chat), FakeContext()))
        check("ignored in group", gmsg.texts, [])

        umsg = FakeMessage(FakeChat(RANDOM_USER, "private"))
        asyncio.run(bot.cmd_scan(FakeUpdate(umsg, umsg.chat, FakeUser(RANDOM_USER)), FakeContext()))
        check("ignored for non-admin", umsg.texts, [])

        # disabled channel
        with Patch(SUBTITLE_CHAT_ID=0):
            dmsg = FakeMessage(FakeChat(ADMIN, "private"))
            asyncio.run(bot.cmd_scan(FakeUpdate(dmsg), FakeContext()))
            check("disabled message", "SUBTITLE_CHAT_ID is not set" in dmsg.texts[0], True)

    # a channel whose first posts are service messages: the status reports
    # them as skipped and still finishes the scan
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}), NoPause():
        channel = {
            1: {"document": None, "caption": "", "date": 1, "unforwardable": True},
            2: {"document": None, "caption": "", "date": 2, "unforwardable": True},
            3: _doc_entry("Solo Leveling S01E01.srt", "Solo Leveling S01E01", 100),
        }
        ctx = FakeContext()
        ctx.bot = FakeBot(channel)
        msg = FakeMessage(FakeChat(ADMIN, "private"))
        asyncio.run(bot.cmd_scan(FakeUpdate(msg), ctx))
        text = msg.texts[-1]
        check("service-post scan still done", "Scan done" in text, True)
        check("no error line", "Scan stopped" in text, False)
        check("skipped line shown", "skipped: 2 message(s)" in text, True)
        check("post indexed after service posts", subtitles.message_ids(), {3})


def test_sub_command() -> None:
    print("\n/sub command (anyone in the group, no AI)")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}):
        seed_solo()

        def run(args, user=RANDOM_USER, fresh=True):
            if fresh:
                bot._user_last.clear()
                bot._chat_last.clear()
            chat = FakeChat(MAIN_GROUP, "supergroup")
            msg = FakeMessage(chat)
            ctx = FakeContext(args=args)
            asyncio.run(bot.cmd_sub(FakeUpdate(msg, chat, FakeUser(user)), ctx))
            return msg

        # plain words: title + episode + language
        msg = run(["Solo", "Leveling", "episode", "3", "sinhala"])
        check("episode file sent", len(msg.documents), 1)
        check("right file", msg.documents[0]["document"], "FILE101")
        cap = msg.documents[0]["kwargs"]["caption"]
        check("caption names the episode", "episode 3" in cap, True)
        markup = msg.documents[0]["kwargs"].get("reply_markup")
        buttons = [b for row in (getattr(markup, "inline_keyboard", None) or []) for b in row]
        check("channel button attached", len(buttons), 1)
        check("channel button url", buttons[0].url, "https://t.me/AniLankaSub/101")

        # S2 E3 short form
        msg = run(["Solo", "Leveling", "S2", "E3"])
        check("season+episode short form", msg.documents[0]["document"], "FILE103")

        # canonical pipe form typed by hand
        msg = run(["Solo Leveling | S1 | E3 | Sinhala"])
        check("pipe form works", msg.documents[0]["document"], "FILE101")

        # a missing episode: honest Sinhala not-found, nothing sent
        msg = run(["Solo", "Leveling", "episode", "9"])
        check("missing episode sends no file", len(msg.documents), 0)
        check("missing episode says not found",
              any("හොයාගන්න බැරි" in t for t in msg.texts), True)

        # no arguments: usage hint
        msg = run([])
        check("usage hint sent", any("/sub Solo Leveling episode 3" in t for t in msg.texts), True)
        check("usage sends no file", len(msg.documents), 0)

        # a multi-file album: whole album as a media group + button message
        add(401, "Frieren S01E01.srt", "Frieren Season 1 Sinhala Subtitles", album="g2")
        add(402, "Frieren S01E02.srt", "", album="g2")
        add(403, "Frieren S01E03.srt", "", album="g2")
        add(404, "Frieren S01E04.srt", "", album="g2")
        msg = run(["Frieren"])
        check("album sent as one media group", len(msg.groups), 1)
        check("album has 4 files", len(msg.groups[0]["media"]), 4)
        check("button follow-up sent",
              any("Channel post" in t for t in msg.texts), True)

        # a batch zip answering an episode request says "complete pack"
        add(201, "Solo Leveling S01 Complete.zip",
            "Solo Leveling Season 1 Complete Batch Sinhala Subtitles", date=2000)
        msg = run(["Solo", "Leveling", "episode", "7"])
        check("batch zip sent", len(msg.documents), 1)
        check("batch zip file", msg.documents[0]["document"], "FILE201")
        check("batch caption says complete pack",
              "complete pack" in msg.documents[0]["kwargs"]["caption"], True)

        # anti-spam: a second /sub right away from the same user is refused
        run(["Solo", "Leveling", "episode", "3"], fresh=False)
        msg = run(["Solo", "Leveling", "episode", "3"], fresh=False)
        check("cooldown refuses the repeat", len(msg.documents), 0)
        check("cooldown message", msg.texts[0], persona.MSG_RATE_LIMIT)

        # subtitle search disabled
        with Patch(SUBTITLE_CHAT_ID=0):
            msg = run(["Solo", "Leveling", "episode", "3"])
            check("disabled sends no file", len(msg.documents), 0)
            check("disabled says so", any("වැඩ කරන්නේ නැහැ" in t for t in msg.texts), True)


def test_answer_sends_document() -> None:
    print("\n_answer flow with a subtitle lookup")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}):
        add(101, "Solo Leveling S01E03.srt", "Solo Leveling S01E03 | Sinhala Subtitles", date=1000)

        calls: list[str] = []

        async def fake_generate(**kwargs):
            calls.append(kwargs.get("user_text", ""))
            if len(calls) == 1:
                return "[[sub:Solo Leveling | S1 | E3 | Sinhala]]"
            return "අන්න Solo Leveling episode 3 එකේ subtitle file එක 🌸"

        orig_generate = bot.gemini.generate
        orig_available = bot.pool.available
        bot.gemini.generate = fake_generate
        bot.pool.available = lambda: ["fake-key"]
        try:
            bot._user_last.clear()
            bot._chat_last.clear()
            chat = FakeChat(MAIN_GROUP, "supergroup")
            msg = FakeMessage(chat)
            update = FakeUpdate(msg, chat, FakeUser(777))
            asyncio.run(bot._answer(update, FakeContext(), "Solo Leveling episode 3 subtitle ekak denna"))
        finally:
            bot.gemini.generate = orig_generate
            bot.pool.available = orig_available

        check("two generations ran", len(calls), 2)
        check("document sent", len(msg.documents), 1)
        doc = msg.documents[0]
        check("document is the indexed file", doc["document"], "FILE101")
        check("caption from second pass", "subtitle file" in doc["kwargs"]["caption"], True)
        markup = doc["kwargs"].get("reply_markup")
        buttons = [b for row in (getattr(markup, "inline_keyboard", None) or []) for b in row]
        check("channel button attached", len(buttons), 1)
        check("channel button url", buttons[0].url, "https://t.me/AniLankaSub/101")
        check("link not pasted in caption", "t.me" in doc["kwargs"]["caption"], False)


def test_answer_multiple_files() -> None:
    print("\n_answer flow with a multi-file album")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}):
        add(401, "Frieren S01E01.srt", "Frieren Season 1 Sinhala Subtitles", album="g2")
        add(402, "Frieren S01E02.srt", "", album="g2")
        add(403, "Frieren S01E03.srt", "", album="g2")

        async def fake_generate(**kwargs):
            if not getattr(fake_generate, "n", 0):
                fake_generate.n = 1
                return "[[sub:Frieren | S1 | E2 | Sinhala]]"
            return "අන්න Frieren episode 2 එකේ subtitle file එක 🌸"

        orig_generate = bot.gemini.generate
        orig_available = bot.pool.available
        bot.gemini.generate = fake_generate
        bot.pool.available = lambda: ["fake-key"]
        try:
            bot._user_last.clear()
            bot._chat_last.clear()
            chat = FakeChat(MAIN_GROUP, "supergroup")
            msg = FakeMessage(chat)
            asyncio.run(bot._answer(FakeUpdate(msg, chat, FakeUser(778)), FakeContext(), "Frieren ep 2 subtitle"))
        finally:
            bot.gemini.generate = orig_generate
            bot.pool.available = orig_available

        check("single matching file sent as document", len(msg.documents), 1)
        check("sent the episode 2 file", msg.documents[0]["document"], "FILE402")


def _run_answer(prompt: str, fake_generate, user_id: int = 781):
    """Run _answer with a fake gemini.generate and return (msg, calls)."""
    calls: list[str] = []

    async def wrapped(**kwargs):
        system = kwargs.get("system", "")
        if system == subtitles.CLASSIFY_PROMPT:
            calls.append("classify")
        elif "SUBTITLE LOOKUP RESULT (live, just now)" in system:
            calls.append("caption")
        elif "SITE LOOKUP RESULT (live, just now)" in system:
            calls.append("site-caption")
        else:
            calls.append("chat")
        return fake_generate(kwargs.get("user_text", ""), system, calls)

    orig_generate = bot.gemini.generate
    orig_available = bot.pool.available
    bot.gemini.generate = wrapped
    bot.pool.available = lambda: ["fake-key"]
    try:
        bot._user_last.clear()
        bot._chat_last.clear()
        chat = FakeChat(MAIN_GROUP, "supergroup")
        msg = FakeMessage(chat)
        asyncio.run(bot._answer(FakeUpdate(msg, chat, FakeUser(user_id)), FakeContext(), prompt))
    finally:
        bot.gemini.generate = orig_generate
        bot.pool.available = orig_available
    return msg, calls


REFUSAL = (
    "අනේ AniLanka site එකේ නම් video එකත් එක්කම Sinhala subtitles බලන්න පුළුවන්, "
    "වෙනම subtitle files නම් දෙන්නේ නැහැ හොඳේ 🌸"
)


def test_subtitle_hint_beats_refusal() -> None:
    print("\nsubtitle request is routed to the index (no 'no separate files' reply)")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}):
        add(101, "Solo Leveling S01E03.srt", "Solo Leveling S01E03 | Sinhala Subtitles", date=1000)

        def fake(prompt, system, calls):
            if system == subtitles.CLASSIFY_PROMPT:
                return "[[sub:Solo Leveling | - | E3 | -]]"
            if "SUBTITLE LOOKUP RESULT" in system:
                return "අන්න Solo Leveling episode 3 එකේ subtitle file එක 🌸"
            # The chat model would have refused if it had been asked.
            return REFUSAL

        msg, calls = _run_answer("මට Solo Leveling episode 3 එකේ උපසිරැසි ඕන", fake)
        check("chat pass skipped", calls, ["classify", "caption"])
        check("document sent", len(msg.documents), 1)
        check("right file", msg.documents[0]["document"], "FILE101")
        caption = msg.documents[0]["kwargs"]["caption"]
        check("caption is the sub caption", "subtitle file" in caption, True)
        check("refusal never sent", any(REFUSAL in t for t in msg.texts), False)
        check("refusal not in caption", REFUSAL in caption, False)


def test_subtitle_hint_classify_garbage_uses_title() -> None:
    print("\nclassifier returns no tag -> title pulled from the message")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}):
        add(201, "Frieren S01E02.srt", "Frieren S01E02", date=1000)

        def fake(prompt, system, calls):
            if system == subtitles.CLASSIFY_PROMPT:
                return "හරි, මම බලන්නම්!"
            return "අන්න Frieren episode 2 🌸"

        msg, calls = _run_answer("Frieren ep 2 subtitle ekak denna", fake, user_id=782)
        check("classify then caption", calls, ["classify", "caption"])
        check("document sent via extracted title", len(msg.documents), 1)
        check("right file", msg.documents[0]["document"], "FILE201")

        # Classifier obeys the format but leaves the title as "-": the title in
        # the message still finds the file.
        def fake_dash(prompt, system, calls):
            if system == subtitles.CLASSIFY_PROMPT:
                return "[[sub:- | - | - | -]]"
            if "No anime title" in system:
                return "මොන anime එකේ subtitle එකද ඕන? 🌸"
            return "අන්න Frieren episode 2 🌸"

        msg2, calls2 = _run_answer("Frieren ep 2 subtitle ekak denna", fake_dash, user_id=785)
        check("dash title -> extracted title used", len(msg2.documents), 1)
        check("dash title right file", msg2.documents[0]["document"], "FILE201")

        # No title anywhere: she asks which anime instead of guessing.
        msg3, _ = _run_answer("මට ඒකේ subtitle එක ඕන", fake_dash, user_id=786)
        check("no title -> nothing sent as document", len(msg3.documents), 0)
        check("no title -> asks which anime", any("මොන anime" in t for t in msg3.texts), True)


def test_subtitle_hint_converts_site_tag() -> None:
    print("\nclassifier fails and chat emits a site tag -> still a subtitle lookup")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}):
        add(301, "Solo Leveling Complete.zip", "Solo Leveling Sinhala Subtitles Batch", date=1000)

        def fake(prompt, system, calls):
            if system == subtitles.CLASSIFY_PROMPT:
                raise RuntimeError("classifier down")
            if "SUBTITLE LOOKUP RESULT (live, just now)" in system:
                return "අන්න Solo Leveling එකේ subtitle files ටික 🌸"
            return "[[site:Solo Leveling]]"

        # No Latin title in the message, so the heuristic cannot help and the
        # chat pass runs - where the model picks a site tag by mistake.
        msg, calls = _run_answer("මට ඒ උපසිරැසි ටික ඕන", fake, user_id=783)
        check("classify failed, chat ran, caption ran", calls, ["classify", "chat", "caption"])
        check("document sent", len(msg.documents), 1)
        check("right file", msg.documents[0]["document"], "FILE301")


def test_anime_question_stays_a_site_question() -> None:
    print("\nplain anime question is not hijacked by the subtitle hint")
    with TempIndex(), Patch(SUBTITLE_CHAT_ID=SUB_CHAT, ADMIN_IDS={ADMIN}):
        add(401, "Solo Leveling S01E03.srt", "Solo Leveling S01E03", date=1000)

        def fake(prompt, system, calls):
            return "අම්මෝ Solo Leveling නම් නියම anime එකක්! 🌸"

        msg, calls = _run_answer("Solo Leveling ගැන කියන්න", fake, user_id=784)
        check("no classify call", "classify" in calls, False)
        check("plain chat reply sent", len(msg.texts) > 0, True)
        check("no document sent", len(msg.documents), 0)


def main() -> int:
    print("=" * 60)
    print(" Natsuki subtitle channel tests")
    print("=" * 60)
    test_parse_request()
    test_looks_like_request()
    test_extract_title_and_value()
    test_parse_markers()
    test_post_link()
    test_tag_parsing()
    test_index_and_stats()
    test_resolve_single()
    test_resolve_batch_and_album()
    test_resolve_edges()
    test_prompt_fallback_buttons()
    test_channel_post_indexing()
    test_pm_forward_backfill()
    test_subs_command()
    test_cursor_and_ids()
    test_scan_channel()
    test_scan_edges()
    test_scan_command()
    test_sub_command()
    test_answer_sends_document()
    test_answer_multiple_files()
    test_subtitle_hint_beats_refusal()
    test_subtitle_hint_classify_garbage_uses_title()
    test_subtitle_hint_converts_site_tag()
    test_anime_question_stays_a_site_question()

    print("\n" + "=" * 60)
    if _failed:
        print(f" {_failed} FAILED, {_passed} passed")
        return 1
    print(f" ALL PASS ({_passed})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
