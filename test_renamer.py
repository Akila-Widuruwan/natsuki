"""
Tests for the PM subtitle file tools (no AI involved).

    python test_renamer.py

Covers filename building (extension keeping, prefix, invalid chars, byte
limit), thumbnail processing (resize/compress into Telegram's 200 KB / 320 px
limits), persistence of prefix + thumbnail, and the five commands plus the
media handler driven through fake Telegram objects.
"""

from __future__ import annotations

import asyncio
import io
import tempfile
from pathlib import Path

import bot
import config
import renamer

GROUP = -1004345825954
ADMIN = 1940743417
CO_ADMIN = 1864182158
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


# --------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------
class FakeDoc:
    def __init__(self, file_id="d1", file_name="old.srt", file_size=None, mime_type="text/plain"):
        self.file_id = file_id
        self.file_name = file_name
        self.file_size = file_size
        self.mime_type = mime_type


class FakePhoto:
    def __init__(self, file_id: str) -> None:
        self.file_id = file_id


class FakeChat:
    def __init__(self, chat_id: int = ADMIN, kind: str = "private") -> None:
        self.id = chat_id
        self.type = kind
        self.title = "Test"
        self.actions: list[str] = []

    async def send_action(self, action, *_a, **_k) -> None:
        self.actions.append(str(action))


class FakeUser:
    def __init__(self, uid: int = ADMIN) -> None:
        self.id = uid
        self.first_name = "Admin"


class FakeMessage:
    def __init__(self, chat: FakeChat | None = None) -> None:
        self.chat = chat or FakeChat()
        self.texts: list[str] = []
        self.docs: list[dict] = []
        self.reply_to_message = None
        self.document = None
        self.photo = None
        self.caption = ""

    async def reply_text(self, text: str, **_kwargs):
        self.texts.append(text)
        return self

    async def reply_document(self, document=None, **kwargs):
        self.docs.append({"document": document, "kwargs": kwargs})
        return self


class FakeFile:
    def __init__(self, data: bytes) -> None:
        self._data = data

    async def download_as_bytearray(self) -> bytearray:
        return bytearray(self._data)


class FakeBot:
    def __init__(self, files: dict[str, bytes] | None = None) -> None:
        self.files = files or {}
        self.requested: list[str] = []

    async def get_file(self, file_id: str):
        self.requested.append(file_id)
        return FakeFile(self.files.get(file_id, b""))


class FakeContext:
    def __init__(self, args: list[str] | None = None, files: dict[str, bytes] | None = None) -> None:
        self.args = args or []
        self.bot = FakeBot(files)


class FakeUpdate:
    def __init__(self, msg: FakeMessage, chat: FakeChat | None = None, user: FakeUser | None = None) -> None:
        self.effective_message = msg
        self.effective_chat = chat or msg.chat
        self.effective_user = user or FakeUser()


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


class TempStore:
    """Point renamer's files at a temp directory for the duration of a test."""

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = (renamer.SETTINGS_PATH, renamer.THUMB_PATH)
        base = Path(self._tmp.name)
        renamer.SETTINGS_PATH = base / "renamer.json"
        renamer.THUMB_PATH = base / "thumb.jpg"
        bot._last_doc.clear()
        bot._last_photo.clear()
        return self

    def __exit__(self, *_exc):
        renamer.SETTINGS_PATH, renamer.THUMB_PATH = self._old
        bot._last_doc.clear()
        bot._last_photo.clear()
        self._tmp.cleanup()
        return False


def make_png(width: int = 1000, height: int = 800, mode: str = "RGB") -> bytes:
    from PIL import Image

    color = (200, 40, 40, 128) if mode == "RGBA" else (200, 40, 40)
    img = Image.new(mode, (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def make_jpeg(width: int = 64, height: int = 64) -> bytes:
    from PIL import Image

    img = Image.new("RGB", (width, height), (20, 120, 220))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return buf.getvalue()


SUB_BYTES = b"WEBVTT\n\n00:00.000 --> 00:01.000\nhello\n"


# --------------------------------------------------------------------------
# Pure logic
# --------------------------------------------------------------------------
def test_clean_name() -> None:
    print("\nclean_name")
    check("collapses spaces", renamer.clean_name("  Solo   Leveling  "), "Solo Leveling")
    check("invalid chars become spaces", renamer.clean_name("Solo: Leveling/S01*E01?"),
          "Solo Leveling S01 E01")
    check("strips leading/trailing dots", renamer.clean_name("..hidden.."), "hidden")
    check("keeps unicode", renamer.clean_name("සිංහල Episode 1"), "සිංහල Episode 1")
    check("empty stays empty", renamer.clean_name("   "), "")
    check("length capped", len(renamer.clean_name("a" * 300)), renamer.MAX_NAME_LEN)


def test_prefix_helpers() -> None:
    print("\nprefix helpers")
    check("clean_prefix strips junk", renamer.clean_prefix("  AniLanka  "), "AniLanka")
    check("clean_prefix keeps underscore", renamer.clean_prefix("AL_"), "AL_")
    check("adds a space separator", renamer.apply_prefix("Episode 1.srt", "AniLanka"),
          "AniLanka Episode 1.srt")
    check("no space after underscore", renamer.apply_prefix("Episode 1.srt", "AL_"),
          "AL_Episode 1.srt")
    check("no space after dash", renamer.apply_prefix("Episode 1.srt", "AL-"),
          "AL-Episode 1.srt")
    check("does not double the prefix", renamer.apply_prefix("AniLanka Episode 1.srt", "AniLanka"),
          "AniLanka Episode 1.srt")
    check("case-insensitive double check", renamer.apply_prefix("anilanka x.srt", "AniLanka"),
          "anilanka x.srt")
    check("empty prefix leaves name alone", renamer.apply_prefix("Episode 1.srt", ""),
          "Episode 1.srt")


def test_build_filename() -> None:
    print("\nbuild_filename")
    check("keeps original extension",
          renamer.build_filename("Solo Leveling S01E01", "old.vtt"), "Solo Leveling S01E01.vtt")
    check("typed subtitle extension wins",
          renamer.build_filename("Solo Leveling S01E01.srt", "old.vtt"), "Solo Leveling S01E01.srt")
    check("prefix applied before extension",
          renamer.build_filename("Solo Leveling S01E01", "old.srt", "AniLanka"),
          "AniLanka Solo Leveling S01E01.srt")
    check("prefix with underscore",
          renamer.build_filename("Solo Leveling S01E01", "old.srt", "AL_"),
          "AL_Solo Leveling S01E01.srt")
    check("already prefixed not doubled",
          renamer.build_filename("AniLanka Solo Leveling S01E01", "old.srt", "AniLanka"),
          "AniLanka Solo Leveling S01E01.srt")
    check("dot inside name is not an extension",
          renamer.build_filename("S01.E01", "old.srt"), "S01.E01.srt")
    check("invalid characters removed",
          renamer.build_filename("Solo: Leveling/S01E01", "old.srt"),
          "Solo Leveling S01E01.srt")
    check("empty new name falls back",
          renamer.build_filename("", "old.srt"), "subtitle.srt")
    check("zip keeps its extension",
          renamer.build_filename("Solo Leveling S01 Pack", "old.zip"),
          "Solo Leveling S01 Pack.zip")
    check("typed zip extension not doubled",
          renamer.build_filename("Solo Leveling S01 Pack.zip", "old.zip"),
          "Solo Leveling S01 Pack.zip")
    check("zip with prefix",
          renamer.build_filename("Solo Leveling S01 Pack", "old.zip", "AniLanka"),
          "AniLanka Solo Leveling S01 Pack.zip")
    check("dots in zip name stay",
          renamer.build_filename("S01.E01.Pack", "old.zip"), "S01.E01.Pack.zip")
    long_sinhala = renamer.build_filename("සිංහල " * 40, "old.srt", "AniLanka")
    check("sinhala byte limit respected",
          len(long_sinhala.encode("utf-8")) <= renamer.MAX_FILENAME_BYTES, True)
    check("sinhala keeps extension", long_sinhala.endswith(".srt"), True)


def test_is_subtitle() -> None:
    print("\nis_subtitle / is_allowed")
    for name in ("a.srt", "a.vtt", "a.ASS", "a.ssa", "a.sub", "a.idx", "a.txt"):
        check(f"{name} accepted", renamer.is_subtitle(name), True)
        check(f"{name} allowed", renamer.is_allowed(name), True)
    for name in ("pack.zip", "pack.RAR", "pack.7z"):
        check(f"{name} allowed as archive", renamer.is_allowed(name), True)
        check(f"{name} is not a bare subtitle", renamer.is_subtitle(name), False)
    for name in ("movie.mp4", "archive.tar", "image.png", "", None):
        check(f"{name!r} rejected", renamer.is_allowed(name), False)


def test_thumb_processing() -> None:
    print("\nthumbnail processing")
    big_png = make_png()
    out, err = renamer.process_thumb(big_png)
    check("big png converted", isinstance(out, bytes) and out.startswith(b"\xff\xd8"), True)
    check("jpeg under 200 KB", len(out or b"") <= renamer.MAX_THUMB_BYTES, True)
    from PIL import Image

    img = Image.open(io.BytesIO(out))
    check("resized within 320 px", max(img.size) <= renamer.MAX_THUMB_SIDE, True)

    rgba = make_png(600, 600, "RGBA")
    out_rgba, _ = renamer.process_thumb(rgba)
    check("rgba png converted", isinstance(out_rgba, bytes) and out_rgba.startswith(b"\xff\xd8"), True)

    small_jpg = make_jpeg()
    out_jpg, err_jpg = renamer.process_thumb(small_jpg)
    check("small jpeg accepted", isinstance(out_jpg, bytes) and err_jpg == "", True)

    out_bad, err_bad = renamer.process_thumb(b"not an image at all")
    check("garbage rejected", out_bad, None)
    check("garbage has a reason", bool(err_bad), True)

    out_empty, err_empty = renamer.process_thumb(b"")
    check("empty rejected", out_empty, None)
    check("empty has a reason", bool(err_empty), True)


def test_persistence() -> None:
    print("\npersistence")
    with TempStore():
        check("no prefix by default", renamer.get_prefix(), "")
        check("set returns cleaned", renamer.set_prefix("  AniLanka "), "AniLanka")
        check("prefix read back", renamer.get_prefix(), "AniLanka")
        check("del returns old", renamer.del_prefix(), "AniLanka")
        check("prefix gone", renamer.get_prefix(), "")
        check("del again returns empty", renamer.del_prefix(), "")

        renamer.SETTINGS_PATH.write_text("{broken json", encoding="utf-8")
        check("corrupt settings tolerated", renamer.get_prefix(), "")

        check("no thumb by default", renamer.has_thumb(), False)
        processed, err = renamer.set_thumb(make_png())
        check("thumb saved", processed is not None and err == "", True)
        check("has_thumb true", renamer.has_thumb(), True)
        check("get_thumb returns bytes", renamer.get_thumb() == processed, True)
        check("del_thumb true", renamer.del_thumb(), True)
        check("has_thumb false after del", renamer.has_thumb(), False)
        check("del_thumb again false", renamer.del_thumb(), False)
        bad, err_bad = renamer.set_thumb(b"garbage")
        check("bad thumb not saved", bad, None)
        check("bad thumb has reason", bool(err_bad), True)


# --------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------
def test_set_prefix_command() -> None:
    print("\n/set_prefix and /del_prefix")
    with TempStore(), Patch(ADMIN_IDS={ADMIN, CO_ADMIN}):
        msg = FakeMessage()
        asyncio.run(bot.cmd_set_prefix(FakeUpdate(msg), FakeContext(["AniLanka"])))
        check("prefix saved", renamer.get_prefix(), "AniLanka")
        check("reply confirms", "Prefix set: AniLanka" in msg.texts[0], True)
        check("reply shows example", "AniLanka Solo Leveling S01E01.srt" in msg.texts[0], True)

        msg2 = FakeMessage()
        asyncio.run(bot.cmd_set_prefix(FakeUpdate(msg2), FakeContext([])))
        check("usage shown with current prefix",
              "Usage: /set_prefix" in msg2.texts[0] and "Current prefix: AniLanka" in msg2.texts[0],
              True)

        group_chat = FakeChat(GROUP, "supergroup")
        gmsg = FakeMessage(group_chat)
        asyncio.run(bot.cmd_set_prefix(FakeUpdate(gmsg, group_chat), FakeContext(["Nope"])))
        check("ignored in group", gmsg.texts, [])
        check("group did not change prefix", renamer.get_prefix(), "AniLanka")

        stranger = FakeUser(RANDOM_USER)
        smsg = FakeMessage()
        asyncio.run(bot.cmd_set_prefix(FakeUpdate(smsg, user=stranger), FakeContext(["Nope"])))
        check("ignored from non-admin", smsg.texts, [])
        check("non-admin did not change prefix", renamer.get_prefix(), "AniLanka")

        dmsg = FakeMessage()
        asyncio.run(bot.cmd_del_prefix(FakeUpdate(dmsg), FakeContext([])))
        check("del confirms old value", "Prefix removed (was: AniLanka)" in dmsg.texts[0], True)
        check("prefix cleared", renamer.get_prefix(), "")

        dmsg2 = FakeMessage()
        asyncio.run(bot.cmd_del_prefix(FakeUpdate(dmsg2), FakeContext([])))
        check("del with none set", dmsg2.texts[0], "No prefix is set.")


def test_media_and_rename() -> None:
    print("\nPM media + /rename")
    with TempStore(), Patch(ADMIN_IDS={ADMIN, CO_ADMIN}):
        # 1. admin sends a subtitle file -> hint + remembered
        chat = FakeChat(ADMIN, "private")
        msg = FakeMessage(chat)
        msg.document = FakeDoc("d1", "Solo Leveling S01E03.srt", 1234)
        asyncio.run(bot.on_pm_media(FakeUpdate(msg), FakeContext()))
        check("document remembered", bot._last_doc[ADMIN]["file_name"], "Solo Leveling S01E03.srt")
        check("hint mentions /rename", "/rename" in msg.texts[0], True)

        # 2. rename via reply, with prefix + thumbnail set
        renamer.set_prefix("AniLanka")
        renamer.set_thumb(make_png())
        rmsg = FakeMessage(chat)
        reply = FakeMessage(chat)
        reply.document = FakeDoc("d1", "old.srt", len(SUB_BYTES))
        rmsg.reply_to_message = reply
        ctx = FakeContext(["Solo", "Leveling", "S01E03"], files={"d1": SUB_BYTES})
        asyncio.run(bot.cmd_rename(FakeUpdate(rmsg), ctx))
        check("document sent back", len(rmsg.docs), 1)
        sent = rmsg.docs[0]
        check("new filename has prefix + ext",
              sent["document"].filename, "AniLanka Solo Leveling S01E03.srt")
        check("file bytes preserved", sent["document"].input_file_content, SUB_BYTES)
        check("thumbnail attached", "thumbnail" in sent["kwargs"], True)
        check("thumbnail is a jpeg InputFile",
              sent["kwargs"]["thumbnail"].filename, "thumb.jpg")
        check("caption names the file", "AniLanka Solo Leveling S01E03.srt" in sent["kwargs"]["caption"], True)
        check("caption notes custom thumb", "thumbnail: custom" in sent["kwargs"]["caption"], True)
        check("quotes the command", sent["kwargs"].get("do_quote"), True)
        check("upload action sent", len(chat.actions) >= 1, True)

        # 3. rename without reply uses the last document sent
        renamer.del_thumb()
        lmsg = FakeMessage(chat)
        lmsg.document = FakeDoc("d2", "Death Note E1.vtt", 500)
        asyncio.run(bot.on_pm_media(FakeUpdate(lmsg), FakeContext()))
        nmsg = FakeMessage(chat)
        ctx2 = FakeContext(["Death", "Note", "E01"], files={"d2": SUB_BYTES})
        asyncio.run(bot.cmd_rename(FakeUpdate(nmsg), ctx2))
        check("last doc used", len(nmsg.docs), 1)
        check("uses original vtt extension",
              nmsg.docs[0]["document"].filename, "AniLanka Death Note E01.vtt")
        check("no thumbnail when unset", "thumbnail" in nmsg.docs[0]["kwargs"], False)
        check("caption notes default thumb", "thumbnail: default" in nmsg.docs[0]["kwargs"]["caption"], True)

        # 4. caption command on the document itself
        cmsg = FakeMessage(chat)
        cmsg.document = FakeDoc("d3", "old.srt", 100)
        cmsg.caption = "/rename Solo Leveling S01E04"
        asyncio.run(bot.on_pm_media(FakeUpdate(cmsg), FakeContext(files={"d3": SUB_BYTES})))
        check("caption rename works", len(cmsg.docs), 1)
        check("caption rename filename",
              cmsg.docs[0]["document"].filename, "AniLanka Solo Leveling S01E04.srt")

        # 4b. a zipped subtitle pack is renamed like any other file
        zmsg = FakeMessage(chat)
        zmsg.document = FakeDoc("z1", "old.zip", 1000, mime_type="application/zip")
        asyncio.run(bot.on_pm_media(FakeUpdate(zmsg), FakeContext()))
        check("zip hint does not refuse", "does not support" in zmsg.texts[0], False)
        check("zip hint mentions /rename", "/rename" in zmsg.texts[0], True)
        zr = FakeMessage(chat)
        zr.reply_to_message = FakeMessage(chat)
        zr.reply_to_message.document = FakeDoc("z1", "old.zip", 1000, mime_type="application/zip")
        asyncio.run(bot.cmd_rename(FakeUpdate(zr), FakeContext(["Solo", "Leveling", "S01", "Pack"],
                                                              files={"z1": b"PK\x03\x04fakezip"})))
        check("zip renamed", len(zr.docs), 1)
        check("zip filename has prefix + .zip",
              zr.docs[0]["document"].filename, "AniLanka Solo Leveling S01 Pack.zip")

        # 5. guards
        big = FakeMessage(chat)
        big.reply_to_message = FakeMessage(chat)
        big.reply_to_message.document = FakeDoc("d4", "big.srt", 11 * 1024 * 1024)
        asyncio.run(bot.cmd_rename(FakeUpdate(big), FakeContext(["New"])))
        check("oversize refused", big.docs, [])
        check("oversize explained", "Too big" in big.texts[0], True)

        not_sub = FakeMessage(chat)
        not_sub.reply_to_message = FakeMessage(chat)
        not_sub.reply_to_message.document = FakeDoc("d5", "movie.mp4", 100)
        asyncio.run(bot.cmd_rename(FakeUpdate(not_sub), FakeContext(["New"])))
        check("non-subtitle refused", not_sub.docs, [])
        check("non-subtitle explained", "Unsupported file type" in not_sub.texts[0], True)

        noname = FakeMessage(chat)
        asyncio.run(bot.cmd_rename(FakeUpdate(noname), FakeContext([])))
        check("empty name asks for usage", "Usage:" in noname.texts[0], True)

        bot._last_doc.clear()
        nodoc = FakeMessage(chat)
        asyncio.run(bot.cmd_rename(FakeUpdate(nodoc), FakeContext(["New"])))
        check("no file asks to send one", "Send me a subtitle file first" in nodoc.texts[0], True)

        gchat = FakeChat(GROUP, "supergroup")
        gmsg = FakeMessage(gchat)
        asyncio.run(bot.cmd_rename(FakeUpdate(gmsg, gchat), FakeContext(["New"])))
        check("/rename ignored in group", gmsg.texts, [])

        # 6. non-admin PM document is ignored completely
        stranger = FakeUser(RANDOM_USER)
        smsg = FakeMessage(FakeChat(RANDOM_USER, "private"))
        smsg.document = FakeDoc("d6", "x.srt", 10)
        asyncio.run(bot.on_pm_media(FakeUpdate(smsg, user=stranger), FakeContext()))
        check("stranger document ignored", smsg.texts, [])
        check("stranger document not stored", RANDOM_USER in bot._last_doc, False)


def test_thumb_commands() -> None:
    print("\n/set_thumb and /del_thumb")
    with TempStore(), Patch(ADMIN_IDS={ADMIN, CO_ADMIN}):
        chat = FakeChat(ADMIN, "private")
        png = make_png()

        # reply to a photo
        msg = FakeMessage(chat)
        reply = FakeMessage(chat)
        reply.photo = [FakePhoto("small"), FakePhoto("big")]
        msg.reply_to_message = reply
        ctx = FakeContext(files={"big": png, "small": b"x"})
        asyncio.run(bot.cmd_set_thumb(FakeUpdate(msg), ctx))
        check("largest photo chosen", ctx.bot.requested, ["big"])
        check("thumb saved", renamer.has_thumb(), True)
        check("reply confirms", "Thumbnail set" in msg.texts[0], True)

        # delete
        dmsg = FakeMessage(chat)
        asyncio.run(bot.cmd_del_thumb(FakeUpdate(dmsg), FakeContext()))
        check("del confirms", "Thumbnail removed" in dmsg.texts[0], True)
        check("thumb gone", renamer.has_thumb(), False)
        dmsg2 = FakeMessage(chat)
        asyncio.run(bot.cmd_del_thumb(FakeUpdate(dmsg2), FakeContext()))
        check("del with none set", dmsg2.texts[0], "No thumbnail is set.")

        # photo sent then /set_thumb without reply
        pmsg = FakeMessage(chat)
        pmsg.photo = [FakePhoto("p1")]
        asyncio.run(bot.on_pm_media(FakeUpdate(pmsg), FakeContext()))
        check("photo remembered", bot._last_photo.get(ADMIN), "p1")
        check("photo hint mentions /set_thumb", "/set_thumb" in pmsg.texts[0], True)

        tmsg = FakeMessage(chat)
        asyncio.run(bot.cmd_set_thumb(FakeUpdate(tmsg), FakeContext(files={"p1": png})))
        check("last photo used for thumb", renamer.has_thumb(), True)

        # caption /set_thumb on an image document
        renamer.del_thumb()
        imsg = FakeMessage(chat)
        imsg.document = FakeDoc("img1", "logo.png", len(png), mime_type="image/png")
        imsg.caption = "/set_thumb"
        asyncio.run(bot.on_pm_media(FakeUpdate(imsg), FakeContext(files={"img1": png})))
        check("caption set_thumb works", renamer.has_thumb(), True)

        # no source
        renamer.del_thumb()
        bot._last_photo.clear()
        emsg = FakeMessage(chat)
        asyncio.run(bot.cmd_set_thumb(FakeUpdate(emsg), FakeContext()))
        check("no source asks for a photo", "Send a photo" in emsg.texts[0], True)

        # garbage image
        gmsg = FakeMessage(chat)
        gmsg.reply_to_message = FakeMessage(chat)
        gmsg.reply_to_message.photo = [FakePhoto("bad")]
        asyncio.run(bot.cmd_set_thumb(FakeUpdate(gmsg), FakeContext(files={"bad": b"junk"})))
        check("bad image rejected", "Could not use that image" in gmsg.texts[0], True)
        check("bad image not saved", renamer.has_thumb(), False)

        # group photo ignored
        gchat = FakeChat(GROUP, "supergroup")
        gpmsg = FakeMessage(gchat)
        gpmsg.photo = [FakePhoto("p2")]
        asyncio.run(bot.on_pm_media(FakeUpdate(gpmsg, gchat), FakeContext()))
        check("group photo ignored", gpmsg.texts, [])


def test_help_lists_tools() -> None:
    print("\n/help")
    with Patch(ADMIN_IDS={ADMIN}):
        msg = FakeMessage()
        asyncio.run(bot.cmd_help(FakeUpdate(msg), FakeContext()))
        text = msg.texts[0]
        for cmd in ("/set_prefix", "/del_prefix", "/rename", "/set_thumb", "/del_thumb"):
            check(f"help mentions {cmd}", cmd in text, True)


def main() -> int:
    print("=" * 60)
    print(" Natsuki subtitle renamer tests")
    print("=" * 60)
    test_clean_name()
    test_prefix_helpers()
    test_build_filename()
    test_is_subtitle()
    test_thumb_processing()
    test_persistence()
    test_set_prefix_command()
    test_media_and_rename()
    test_thumb_commands()
    test_help_lists_tools()

    print("\n" + "=" * 60)
    if _failed:
        print(f" {_failed} FAILED, {_passed} passed")
        return 1
    print(f" ALL PASS ({_passed})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
