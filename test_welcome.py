"""
Tests for welcome messages: greeting new members and the admin commands that
edit the welcome text.

    python test_welcome.py

No network, no real Telegram: messages, the bot and member updates are fakes.
The things worth protecting:

  * a join must be greeted exactly once, even when Telegram reports it twice
    (new_chat_members service message + chat_member update)
  * /setwelcome as a reply captures text/caption formatting, GIF/photo/video
    and URL buttons, and the greeting is sent with the same media + buttons
  * admin text stays plain text (HTML is escaped), while {mention} is real HTML
  * only admins can change or reset the welcome
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

import anilanka
import bot
import config
import memory as memory_mod
import welcome

GROUP = -1004345825954
OTHER_GROUP = -1009999999999
ADMIN = 1940743417
RANDOM_USER = 555000111
BOT_ID = 999000111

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


class Chat:
    def __init__(self, chat_id: int, kind: str = "supergroup", title: str = "AniLanka") -> None:
        self.id = chat_id
        self.type = kind
        self.title = title


class User:
    def __init__(self, uid: int, first_name: str = "Akila", is_bot: bool = False) -> None:
        self.id = uid
        self.first_name = first_name
        self.is_bot = is_bot


class Media:
    def __init__(self, file_id: str) -> None:
        self.file_id = file_id


class FakeMessage:
    def __init__(self, chat: Chat, text=None, message_id: int = 1) -> None:
        self.chat = chat
        self.chat_id = chat.id
        self.text = text
        self.message_id = message_id
        self.new_chat_members = []
        self.reply_to_message = None
        self.reply_markup = None
        self.photo = None
        self.animation = None
        self.video = None
        self.sticker = None
        self.text_html = None
        self.caption_html = None
        # every reply sent through this message: (kind, text, kwargs)
        self.replies: list[tuple[str, str, dict]] = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(("text", text, kwargs))
        return FakeMessage(self.chat, text)

    async def reply_photo(self, **kwargs):
        self.replies.append(("photo", kwargs.get("caption") or "", kwargs))
        return FakeMessage(self.chat)

    async def reply_animation(self, **kwargs):
        self.replies.append(("animation", kwargs.get("caption") or "", kwargs))
        return FakeMessage(self.chat)

    async def reply_video(self, **kwargs):
        self.replies.append(("video", kwargs.get("caption") or "", kwargs))
        return FakeMessage(self.chat)


class FakeBot:
    id = BOT_ID
    username = "Nethukii_bot"

    def __init__(self) -> None:
        # (kind, chat_id, text/caption, kwargs)
        self.sent: list[tuple[str, int, str, dict]] = []

    async def send_message(self, chat_id=None, text="", **kwargs):
        self.sent.append(("text", chat_id, text, kwargs))
        return FakeMessage(Chat(chat_id), text)

    async def send_photo(self, chat_id=None, **kwargs):
        self.sent.append(("photo", chat_id, kwargs.get("caption") or "", kwargs))
        return FakeMessage(Chat(chat_id))

    async def send_animation(self, chat_id=None, **kwargs):
        self.sent.append(("animation", chat_id, kwargs.get("caption") or "", kwargs))
        return FakeMessage(Chat(chat_id))

    async def send_video(self, chat_id=None, **kwargs):
        self.sent.append(("video", chat_id, kwargs.get("caption") or "", kwargs))
        return FakeMessage(Chat(chat_id))


class Context:
    def __init__(self) -> None:
        self.bot = FakeBot()


class Update:
    def __init__(self, chat: Chat, user: User, message=None) -> None:
        self.effective_chat = chat
        self.effective_user = user
        self.effective_message = message
        self.chat_member = None


class FakeMember:
    def __init__(self, user: User, status: str, is_member=None) -> None:
        self.user = user
        self.status = status
        if is_member is not None:
            self.is_member = is_member


class FakeChange:
    def __init__(self, old: FakeMember, new: FakeMember) -> None:
        self.old_chat_member = old
        self.new_chat_member = new


class Patch:
    """Temporarily swap config values, then put them back."""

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


class TempMemory:
    """A throwaway memory DB wired into bot.memory for the duration."""

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._path = Path(self._tmp.name) / "test.db"
        self.mem = memory_mod.Memory(self._path)
        self._old = bot.memory
        bot.memory = self.mem
        return self.mem

    def __exit__(self, *_exc):
        bot.memory = self._old
        self.mem.close()
        self._tmp.cleanup()
        return False


def group_patch(**extra):
    base = dict(ALLOWED_CHAT_IDS={GROUP}, ADMIN_IDS={ADMIN}, WELCOME_ENABLED=True)
    base.update(extra)
    return Patch(**base)


def keyboard(*rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(label, url=url) for label, url in row] for row in rows]
    )


def saved_spec(mem) -> dict | None:
    return welcome.loads(mem.get_setting(welcome.KEY))


# --------------------------------------------------------------------------
# memory settings
# --------------------------------------------------------------------------
def test_memory_settings() -> None:
    print("\nsettings survive in the memory DB")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "s.db"
        mem = memory_mod.Memory(path)
        check("missing setting -> default", mem.get_setting("welcome_spec"), "")
        check("missing setting -> custom default", mem.get_setting("x", "fallback"), "fallback")
        mem.set_setting("welcome_spec", "first")
        check("set then get", mem.get_setting("welcome_spec"), "first")
        mem.set_setting("welcome_spec", "second")
        check("overwrite", mem.get_setting("welcome_spec"), "second")
        mem.close()

        again = memory_mod.Memory(path)
        check("persisted after reopen", again.get_setting("welcome_spec"), "second")
        check("delete returns True", again.delete_setting("welcome_spec"), True)
        check("delete removes it", again.get_setting("welcome_spec"), "")
        check("delete again returns False", again.delete_setting("welcome_spec"), False)
        again.close()

    # /reset clears messages only - a custom welcome must survive it.
    with TempMemory() as mem:
        mem.set_setting("welcome_spec", "keep me")
        mem.clear(GROUP)
        check("clear(messages) keeps settings", mem.get_setting("welcome_spec"), "keep me")


# --------------------------------------------------------------------------
# parsing a replied-to message
# --------------------------------------------------------------------------
def test_parse_message() -> None:
    print("\ncapturing a replied message")
    chat = Chat(GROUP)

    # plain formatted text with buttons
    msg = FakeMessage(chat, "/setwelcome")
    msg.text_html = "<b>Hi</b> {mention} — <a href=\"https://x.invalid\">link</a>"
    msg.reply_markup = keyboard(
        [("🎬 Watch", "{site}"), ("📢 Channel", "https://t.me/AniLankaMain")],
        [("🔍 Search", "https://anilanka.netlify.app/search")],
    )
    spec, err = welcome.parse_message(msg)
    check("text captured", spec["kind"], "text")
    check("no file for text", spec["file_id"], "")
    check("formatting kept", "<b>Hi</b>" in spec["text"], True)
    check("link kept", 'href="https://x.invalid"' in spec["text"], True)
    check("buttons captured", spec["buttons"], [
        [["🎬 Watch", "{site}"], ["📢 Channel", "https://t.me/AniLankaMain"]],
        [["🔍 Search", "https://anilanka.netlify.app/search"]],
    ])

    # fallback when PTB's *_html helper is not available
    plain = FakeMessage(chat, "<b>raw</b> & text")
    spec, _ = welcome.parse_message(plain)
    check("plain text escaped", spec["text"], "&lt;b&gt;raw&lt;/b&gt; &amp; text")

    # photo: largest size is used
    photo = FakeMessage(chat)
    photo.photo = [Media("small"), Media("medium"), Media("big")]
    photo.caption_html = "Nice photo {name}"
    photo.reply_markup = keyboard([("Go", "https://x.invalid")])
    spec, _ = welcome.parse_message(photo)
    check("photo captured", spec["kind"], "photo")
    check("largest photo picked", spec["file_id"], "big")
    check("caption kept", spec["text"], "Nice photo {name}")
    check("photo buttons kept", len(spec["buttons"][0]), 1)

    # GIF (animation)
    gif = FakeMessage(chat)
    gif.animation = Media("GIF1")
    gif.caption_html = "GIF caption"
    spec, _ = welcome.parse_message(gif)
    check("GIF captured", spec["kind"], "animation")
    check("GIF file id", spec["file_id"], "GIF1")
    check("GIF caption", spec["text"], "GIF caption")

    # video
    video = FakeMessage(chat)
    video.video = Media("VID1")
    spec, _ = welcome.parse_message(video)
    check("video captured", spec["kind"], "video")
    check("video file id", spec["file_id"], "VID1")
    check("video without caption -> empty", spec["text"], "")

    # unsupported kinds
    for label, setup in [
        ("sticker", lambda m: setattr(m, "sticker", Media("S1"))),
        ("empty message", lambda m: None),
    ]:
        m = FakeMessage(chat)
        setup(m)
        spec, err = welcome.parse_message(m)
        check(f"{label}: rejected", spec, None)
        check(f"{label}: error mentions what to send", "GIF" in err and "video" in err, True)

    # non-URL buttons (callbacks etc.) are dropped, URL buttons kept
    mixed = FakeMessage(chat, "hi")
    mixed.reply_markup = InlineKeyboardMarkup([[
        InlineKeyboardButton("Callback", callback_data="x"),
        InlineKeyboardButton("URL", url="https://x.invalid"),
    ]])
    spec, _ = welcome.parse_message(mixed)
    check("non-URL buttons dropped", spec["buttons"], [[["URL", "https://x.invalid"]]])

    # limits
    long_text = FakeMessage(chat, "x")
    long_text.text_html = "x" * (welcome.MAX_TEXT + 1)
    spec, err = welcome.parse_message(long_text)
    check("text over limit rejected", spec, None)
    check("text limit in error", str(welcome.MAX_TEXT) in err, True)

    long_cap = FakeMessage(chat)
    long_cap.photo = [Media("P")]
    long_cap.caption_html = "x" * (welcome.MAX_CAPTION + 1)
    spec, err = welcome.parse_message(long_cap)
    check("caption over limit rejected", spec, None)
    check("caption limit in error", str(welcome.MAX_CAPTION) in err, True)


def test_storage_roundtrip() -> None:
    print("\nspec storage")
    spec = {
        "kind": "animation",
        "file_id": "GIF1",
        "text": "<b>hi</b> {mention}",
        "buttons": [[["Watch", "{site}"]]],
    }
    raw = welcome.dumps(spec)
    check("roundtrip kind", welcome.loads(raw)["kind"], "animation")
    check("roundtrip file_id", welcome.loads(raw)["file_id"], "GIF1")
    check("roundtrip text", welcome.loads(raw)["text"], "<b>hi</b> {mention}")
    check("roundtrip buttons", welcome.loads(raw)["buttons"], [[["Watch", "{site}"]]])
    check("broken json -> None", welcome.loads("{not json"), None)
    check("empty -> None", welcome.loads(""), None)
    check("unknown kind -> None", welcome.loads('{"kind":"sticker","file_id":"x"}'), None)
    check("media without file_id -> None", welcome.loads('{"kind":"photo","file_id":""}'), None)
    check("text without file_id is fine",
          welcome.loads('{"kind":"text","text":"hi"}')["file_id"], "")

    legacy = welcome.legacy_spec("<b>old</b> & plain")
    check("legacy plain text escaped", legacy["text"], "&lt;b&gt;old&lt;/b&gt; &amp; plain")
    check("legacy has no buttons", legacy["buttons"], [])


# --------------------------------------------------------------------------
# rendering for one member
# --------------------------------------------------------------------------
def test_render() -> None:
    print("\nrendering for one member")
    spec = {
        "kind": "text",
        "file_id": "",
        "text": "<b>Hi</b> {name}, welcome to {chat}! {bot_mention} {site} {channel} {credit}",
        "buttons": [
            [("🎬 {name}", "{site}"), ("📢 {channel}", "{channel}")],
        ],
    }
    out = welcome.render(spec, user_id=7, first_name="A<B>", chat_title="AniLanka & Co",
                         bot_username="Nethukii_bot")
    text = out["text"]
    mention = '<a href="tg://user?id=7">A&lt;B&gt;</a>'
    check("no {mention} -> no tag added", "tg://user" in text, False)
    check("no {mention} -> text starts as written", text.startswith("<b>Hi</b> A&lt;B&gt;,"), True)
    check("formatting preserved", "<b>Hi</b>" in text, True)
    check("member name escaped", "A&lt;B&gt;" in text, True)
    check("group title escaped", "AniLanka &amp; Co" in text, True)
    check("{bot_mention} filled", "@Nethukii_bot" in text, True)
    check("{site} filled", anilanka.SITE_URL in text, True)
    check("{channel} filled", anilanka.CHANNEL_URL in text, True)
    check("{credit} filled", anilanka.CREDIT_LINE in text, True)
    check("no tokens left", "{" in text, False)

    buttons = out["buttons"]
    check("button label filled", buttons[0][0][0], "🎬 A<B>")
    check("button url filled", buttons[0][0][1], anilanka.SITE_URL)
    check("second button filled", buttons[0][1], ("📢 " + anilanka.CHANNEL_URL, anilanka.CHANNEL_URL))

    explicit = dict(spec, text="Hello {mention}!")
    out = welcome.render(explicit, user_id=7, first_name="Akila", chat_title="AniLanka",
                         bot_username="Nethukii_bot")
    check("explicit {mention} kept in place", out["text"], "Hello " + mention.replace("A&lt;B&gt;", "Akila") + "!")
    check("mention appears only once", out["text"].count("tg://user?id=7"), 1)

    mid = dict(spec, text="Line one\n{mention} line two\n{name}")
    out = welcome.render(mid, user_id=7, first_name="Akila", chat_title="AniLanka",
                         bot_username="Nethukii_bot")
    check("mention stays exactly where placed",
          out["text"], "Line one\n" + mention.replace("A&lt;B&gt;", "Akila") + " line two\nAkila")

    empty_cap = welcome.render(dict(spec, text=""), user_id=7, first_name="Akila",
                               chat_title="AniLanka", bot_username="Nethukii_bot")
    check("empty template stays empty (no tag)", empty_cap["text"], "")

    empty_name = welcome.render(dict(spec, text="Hello {name} {bot_mention}"), user_id=8,
                                first_name="", chat_title="AniLanka", bot_username="")
    check("empty name falls back to මිතුරා", "Hello මිතුරා" in empty_name["text"], True)
    check("no username -> නෙතුකි", "නෙතුකි" in empty_name["text"], True)

    builtins = [
        t.format(
            mention="<a>x</a>", chat="AniLanka", bot_mention="@Nethukii_bot",
            site=anilanka.SITE_URL, channel=anilanka.CHANNEL_URL,
            credit=anilanka.CREDIT_LINE,
        )
        for t in anilanka._WELCOMES
    ]
    picks = [
        anilanka.welcome_text(mention="<a>x</a>", chat_title="AniLanka",
                              bot_username="Nethukii_bot")
        for _ in range(30)
    ]
    check("built-in templates still work", all(p in builtins for p in picks), True)


# --------------------------------------------------------------------------
# /setwelcome, /resetwelcome, /welcome
# --------------------------------------------------------------------------
def admin_update(text: str, replied=None, chat_id: int = GROUP,
                 user_id: int = ADMIN, name: str = "Akila"):
    chat = Chat(chat_id)
    user = User(user_id, name)
    msg = FakeMessage(chat, text)
    msg.reply_to_message = replied
    return Update(chat, user, msg), msg


def test_setwelcome_reply() -> None:
    print("\n/setwelcome as a reply to a message")
    with TempMemory() as mem, group_patch():
        ctx = Context()

        # text with formatting + buttons
        target = FakeMessage(Chat(GROUP), "template")
        target.text_html = "<b>Welcome</b> {mention} to {chat}!"
        target.reply_markup = keyboard([("🎬 Watch", "{site}")])
        upd, msg = admin_update("/setwelcome", replied=target)
        asyncio.run(bot.cmd_setwelcome(upd, ctx))

        spec = saved_spec(mem)
        check("spec saved", spec is not None, True)
        check("saved kind text", spec["kind"], "text")
        check("saved formatting", spec["text"], "<b>Welcome</b> {mention} to {chat}!")
        check("saved buttons", spec["buttons"], [[["🎬 Watch", "{site}"]]])
        check("legacy key not used", mem.get_setting(welcome.LEGACY_KEY), "")
        check("confirmation sent first", "save" in msg.replies[0][1], True)
        check("preview sent after confirmation", len(msg.replies), 2)
        kind, text, kwargs = msg.replies[1]
        check("preview is a text message", kind, "text")
        check("preview uses HTML", kwargs.get("parse_mode") is not None, True)
        check("preview tags the admin", f'tg://user?id={ADMIN}' in text, True)
        check("preview fills {chat}", "to AniLanka!" in text, True)
        check("preview keeps bold", "<b>Welcome</b>" in text, True)
        kb = kwargs.get("reply_markup")
        check("preview has buttons", kb is not None, True)
        check("button label", kb.inline_keyboard[0][0].text, "🎬 Watch")
        check("button url filled", kb.inline_keyboard[0][0].url, anilanka.SITE_URL)

        # a message without {mention} is sent exactly as written - no tag on top
        plain_target = FakeMessage(Chat(GROUP), "template")
        plain_target.text_html = "ආයුබෝවන්! {chat} එකට සාදරයෙන් පිළිගන්නවා 🌸"
        upd, msg = admin_update("/setwelcome", replied=plain_target)
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        kind, text, kwargs = msg.replies[1]
        check("no {mention} -> no tag in preview", "tg://user" in text, False)
        check("no {mention} -> text starts as written", text.startswith("ආයුබෝවන්!"), True)
        check("no {mention} -> {chat} still filled", "AniLanka එකට" in text, True)
        check("no {mention} -> template saved as-is",
              saved_spec(mem)["text"], "ආයුබෝවන්! {chat} එකට සාදරයෙන් පිළිගන්නවා 🌸")

        # GIF with caption + buttons
        gif = FakeMessage(Chat(GROUP))
        gif.animation = Media("GIF_FILE")
        gif.caption_html = "අලුත් මෙම්බර් {mention} 🎉"
        gif.reply_markup = keyboard([("Site", "{site}")])
        upd, msg = admin_update("/setwelcome", replied=gif)
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        spec = saved_spec(mem)
        check("GIF spec saved", spec["kind"], "animation")
        check("GIF file id saved", spec["file_id"], "GIF_FILE")
        kind, caption, kwargs = msg.replies[1]
        check("preview sends the GIF", kind, "animation")
        check("preview animation file", kwargs.get("animation"), "GIF_FILE")
        check("preview caption tagged", f'tg://user?id={ADMIN}' in caption, True)
        check("preview caption text", "අලුත් මෙම්බර්" in caption, True)
        check("preview GIF has buttons", kwargs.get("reply_markup") is not None, True)

        # photo without caption: caption stays empty, nothing is added on top
        photo = FakeMessage(Chat(GROUP))
        photo.photo = [Media("small"), Media("PHOTO_BIG")]
        upd, msg = admin_update("/setwelcome", replied=photo)
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        spec = saved_spec(mem)
        check("photo spec saved", spec["kind"], "photo")
        check("photo biggest size saved", spec["file_id"], "PHOTO_BIG")
        kind, caption, kwargs = msg.replies[1]
        check("preview sends the photo", kind, "photo")
        check("empty caption stays empty", caption, "")
        check("no caption sent at all", kwargs.get("caption"), None)

        # replying to a sticker is rejected politely, old spec stays
        sticker = FakeMessage(Chat(GROUP))
        sticker.sticker = Media("STK")
        upd, msg = admin_update("/setwelcome", replied=sticker)
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("sticker rejected: single error reply", len(msg.replies), 1)
        check("sticker error explains", "GIF" in msg.replies[0][1], True)
        check("previous spec kept", saved_spec(mem)["kind"], "photo")

        # too-long caption rejected
        long_gif = FakeMessage(Chat(GROUP))
        long_gif.animation = Media("G2")
        long_gif.caption_html = "y" * (welcome.MAX_CAPTION + 1)
        upd, msg = admin_update("/setwelcome", replied=long_gif)
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("long caption rejected", saved_spec(mem)["file_id"], "PHOTO_BIG")
        check("long caption error sent", str(welcome.MAX_CAPTION) in msg.replies[0][1], True)

        # non-admin cannot set
        upd, msg = admin_update("/setwelcome", replied=target, user_id=RANDOM_USER)
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("non-admin reply ignored", saved_spec(mem)["file_id"], "PHOTO_BIG")
        check("non-admin gets no reply", len(msg.replies), 0)


def test_setwelcome_inline() -> None:
    print("\n/setwelcome <text> (plain text form)")
    with TempMemory() as mem, group_patch():
        ctx = Context()
        upd, msg = admin_update("/setwelcome {mention} hello {name}")
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("legacy plain saved", mem.get_setting(welcome.LEGACY_KEY), "{mention} hello {name}")
        check("spec key cleared", mem.get_setting(welcome.KEY), "")
        check("confirmation sent", "save" in msg.replies[0][1], True)
        kind, text, kwargs = msg.replies[1]
        check("preview is text", kind, "text")
        check("preview tags the admin", f'tg://user?id={ADMIN}' in text, True)
        check("preview fills name", "hello Akila" in text, True)

        # the legacy text is plain: HTML typed by the admin must be escaped
        upd, msg = admin_update("/setwelcome <b>bold</b> & stuff")
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        preview = msg.replies[1][1]
        check("legacy HTML escaped", "&lt;b&gt;bold&lt;/b&gt; &amp; stuff" in preview, True)
        check("legacy raw HTML not sent", "<b>" in preview, False)

        # command addressed to the bot explicitly
        upd, msg = admin_update("/setwelcome@Nethukii_bot just hi")
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("@bot command form saves body", mem.get_setting(welcome.LEGACY_KEY), "just hi")

        # multiline body keeps its newlines
        upd, msg = admin_update("/setwelcome line one\nline two\nline three")
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("multiline saved intact", mem.get_setting(welcome.LEGACY_KEY),
              "line one\nline two\nline three")

    print("\n/setwelcome validation")
    with TempMemory() as mem, group_patch():
        ctx = Context()
        upd, msg = admin_update("/setwelcome")
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("no reply, no text -> nothing saved",
              mem.get_setting(welcome.KEY) + mem.get_setting(welcome.LEGACY_KEY), "")
        help_text = msg.replies[0][1]
        check("help explains the reply method", "reply" in help_text.lower(), True)
        check("help mentions GIF", "GIF" in help_text, True)
        check("help mentions buttons", "buttons" in help_text, True)
        check("help lists {mention}", "{mention}" in help_text, True)
        check("help lists {name}", "{name}" in help_text, True)
        check("help lists /resetwelcome", "/resetwelcome" in help_text, True)
        check("help lists /welcome", "/welcome" in help_text, True)

        long_text = "/setwelcome " + "x" * (welcome.MAX_TEXT + 5)
        upd, msg = admin_update(long_text)
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("too long -> rejected", mem.get_setting(welcome.LEGACY_KEY), "")
        check("too long -> explains limit", str(welcome.MAX_TEXT) in msg.replies[0][1], True)

        upd, msg = admin_update("/setwelcome hacked", user_id=RANDOM_USER)
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("non-admin ignored", mem.get_setting(welcome.LEGACY_KEY), "")
        check("non-admin gets no reply", len(msg.replies), 0)


def test_resetwelcome() -> None:
    print("\n/resetwelcome")
    with TempMemory() as mem, group_patch():
        ctx = Context()
        mem.set_setting(welcome.KEY, welcome.dumps({
            "kind": "text", "file_id": "", "text": "custom", "buttons": [],
        }))
        mem.set_setting(welcome.LEGACY_KEY, "old plain")
        upd, msg = admin_update("/resetwelcome")
        asyncio.run(bot.cmd_resetwelcome(upd, ctx))
        check("spec removed", mem.get_setting(welcome.KEY), "")
        check("legacy removed", mem.get_setting(welcome.LEGACY_KEY), "")
        check("reply confirms default", "default" in msg.replies[0][1], True)

        upd, msg = admin_update("/resetwelcome")
        asyncio.run(bot.cmd_resetwelcome(upd, ctx))
        check("second reset says none set", "default" in msg.replies[0][1], True)

        mem.set_setting(welcome.KEY, "custom")
        upd, msg = admin_update("/resetwelcome", user_id=RANDOM_USER)
        asyncio.run(bot.cmd_resetwelcome(upd, ctx))
        check("non-admin cannot reset", mem.get_setting(welcome.KEY), "custom")
        check("non-admin gets no reply", len(msg.replies), 0)


def test_preview() -> None:
    print("\n/welcome preview")
    with TempMemory() as mem, group_patch():
        ctx = Context()
        upd, msg = admin_update("/welcome")
        asyncio.run(bot.cmd_welcome(upd, ctx))
        check("header + welcome sent", len(msg.replies), 2)
        header = msg.replies[0][1]
        check("default preview header", "preview (default)" in header, True)
        check("header explains editing", "/setwelcome" in header and "/resetwelcome" in header, True)
        check("built-in welcome sent", msg.replies[1][0], "text")
        check("built-in tags the admin", f'tg://user?id={ADMIN}' in msg.replies[1][1], True)

        mem.set_setting(welcome.KEY, welcome.dumps({
            "kind": "photo", "file_id": "PH", "text": "Custom {mention}",
            "buttons": [[["Watch", "{site}"]]],
        }))
        upd, msg = admin_update("/welcome")
        asyncio.run(bot.cmd_welcome(upd, ctx))
        header = msg.replies[0][1]
        check("custom preview header", "preview (custom)" in header, True)
        check("custom preview sends the photo", msg.replies[1][0], "photo")
        check("custom preview photo id", msg.replies[1][2].get("photo"), "PH")
        check("custom preview buttons", msg.replies[1][2].get("reply_markup") is not None, True)

        upd, msg = admin_update("/welcome", user_id=RANDOM_USER)
        asyncio.run(bot.cmd_welcome(upd, ctx))
        check("non-admin gets no preview", len(msg.replies), 0)


# --------------------------------------------------------------------------
# greeting new members
# --------------------------------------------------------------------------
def join_update(chat_id: int, members: list[User], chat_title: str = "AniLanka"):
    chat = Chat(chat_id, title=chat_title)
    msg = FakeMessage(chat)
    msg.new_chat_members = members
    upd = Update(chat, members[0], msg)
    return upd, msg


def test_on_new_members() -> None:
    print("\nnew_chat_members greeting (text spec + buttons)")
    with TempMemory() as mem, group_patch():
        bot._welcomed_recent.clear()
        ctx = Context()
        mem.set_setting(welcome.KEY, welcome.dumps({
            "kind": "text", "file_id": "",
            "text": "<b>Hi</b> {mention} ({name}) at {chat}",
            "buttons": [[["🎬 Watch", "{site}"]]],
        }))

        upd, msg = join_update(GROUP, [User(101, "Nimal")])
        asyncio.run(bot.on_new_members(upd, ctx))
        check("greeted once", len(msg.replies), 1)
        kind, text, kwargs = msg.replies[0]
        check("sent as text", kind, "text")
        check("tags the new member", 'tg://user?id=101' in text, True)
        check("uses member name", "Nimal" in text, True)
        check("formatting kept", "<b>Hi</b>" in text, True)
        check("sent as HTML", kwargs.get("parse_mode") is not None, True)
        check("does not quote the service message", kwargs.get("do_quote"), False)
        kb = kwargs.get("reply_markup")
        check("welcome carries buttons", kb is not None, True)
        check("button label", kb.inline_keyboard[0][0].text, "🎬 Watch")
        check("button url", kb.inline_keyboard[0][0].url, anilanka.SITE_URL)

        # same join delivered again -> no second greeting
        asyncio.run(bot.on_new_members(upd, ctx))
        check("duplicate join event deduped", len(msg.replies), 1)

        # someone else joining still gets greeted
        upd2, msg2 = join_update(GROUP, [User(102, "Kamal")])
        asyncio.run(bot.on_new_members(upd2, ctx))
        check("another member greeted", len(msg2.replies), 1)

        # HTML in a member's name is escaped
        upd3, msg3 = join_update(GROUP, [User(103, "<b>Bad</b>")])
        asyncio.run(bot.on_new_members(upd3, ctx))
        text3 = msg3.replies[0][1]
        check("member name escaped", "&lt;b&gt;Bad&lt;/b&gt;" in text3, True)
        check("raw name HTML never sent", "<b>Bad</b>" in text3, False)

        # bulk joins are capped at three greetings
        many = [User(200 + i, f"U{i}") for i in range(6)]
        upd4, msg4 = join_update(GROUP, many)
        asyncio.run(bot.on_new_members(upd4, ctx))
        check("bulk join capped at 3", len(msg4.replies), 3)

        # bots joining are not greeted
        upd5, msg5 = join_update(GROUP, [User(301, "OtherBot", is_bot=True)])
        asyncio.run(bot.on_new_members(upd5, ctx))
        check("other bots not greeted", len(msg5.replies), 0)

        # the bot itself being added gets the intro, not a member welcome
        upd6, msg6 = join_update(GROUP, [User(BOT_ID, "Nethuki", is_bot=True)])
        asyncio.run(bot.on_new_members(upd6, ctx))
        check("bot-added intro sent", len(msg6.replies), 1)
        check("intro is the bot-added text", "හායි හායි" in msg6.replies[0][1], True)

    print("\nnew_chat_members greeting (GIF and photo specs)")
    with TempMemory() as mem, group_patch():
        bot._welcomed_recent.clear()
        ctx = Context()
        mem.set_setting(welcome.KEY, welcome.dumps({
            "kind": "animation", "file_id": "GIF1",
            "text": "Hi {mention} 🎉 {name}",
            "buttons": [[["Site", "{site}"]]],
        }))
        upd, msg = join_update(GROUP, [User(111, "GifFan")])
        asyncio.run(bot.on_new_members(upd, ctx))
        kind, caption, kwargs = msg.replies[0]
        check("GIF welcome sent as animation", kind, "animation")
        check("GIF file id used", kwargs.get("animation"), "GIF1")
        check("caption tagged", 'tg://user?id=111' in caption, True)
        check("caption uses name", "GifFan" in caption, True)
        check("caption is HTML", kwargs.get("parse_mode") is not None, True)
        check("GIF welcome has buttons", kwargs.get("reply_markup") is not None, True)

        bot._welcomed_recent.clear()
        mem.set_setting(welcome.KEY, welcome.dumps({
            "kind": "photo", "file_id": "PH1", "text": "Photo {mention}", "buttons": [],
        }))
        upd, msg = join_update(GROUP, [User(112, "PicFan")])
        asyncio.run(bot.on_new_members(upd, ctx))
        kind, caption, kwargs = msg.replies[0]
        check("photo welcome sent as photo", kind, "photo")
        check("photo file id used", kwargs.get("photo"), "PH1")
        check("photo caption tagged", 'tg://user?id=112' in caption, True)

        bot._welcomed_recent.clear()
        mem.set_setting(welcome.KEY, welcome.dumps({
            "kind": "video", "file_id": "VD1", "text": "", "buttons": [],
        }))
        upd, msg = join_update(GROUP, [User(113, "VidFan")])
        asyncio.run(bot.on_new_members(upd, ctx))
        kind, caption, kwargs = msg.replies[0]
        check("video welcome sent as video", kind, "video")
        check("video file id used", kwargs.get("video"), "VD1")
        check("empty caption stays empty (no tag added)", caption, "")
        check("no caption sent at all", kwargs.get("caption"), None)

        # a stale file id falls back to a plain text welcome instead of silence
        bot._welcomed_recent.clear()
        mem.set_setting(welcome.KEY, welcome.dumps({
            "kind": "animation", "file_id": "GONE", "text": "Hi {mention}", "buttons": [],
        }))
        upd, msg = join_update(GROUP, [User(114, "Fallback")])

        async def boom(**kwargs):
            from telegram.error import BadRequest
            raise BadRequest("wrong file identifier")

        msg.reply_animation = boom
        asyncio.run(bot.on_new_members(upd, ctx))
        check("bad file id falls back to text", len(msg.replies), 1)
        check("fallback is plain text", msg.replies[0][0], "text")
        check("fallback keeps the member name", "Hi Fallback" in msg.replies[0][1], True)
        check("fallback has no HTML tags", "<a href" in msg.replies[0][1], False)

    print("\nnew_chat_members greeting (built-in default)")
    with TempMemory() as mem, group_patch():
        bot._welcomed_recent.clear()
        ctx = Context()
        upd, msg = join_update(GROUP, [User(115, "Default")])
        asyncio.run(bot.on_new_members(upd, ctx))
        kind, text, kwargs = msg.replies[0]
        check("built-in welcome sent as text", kind, "text")
        check("built-in tags the member", 'tg://user?id=115' in text, True)
        check("built-in has no buttons", kwargs.get("reply_markup"), None)

    print("\nnew_chat_members gating")
    with TempMemory() as mem, group_patch():
        bot._welcomed_recent.clear()
        ctx = Context()
        upd, msg = join_update(OTHER_GROUP, [User(401, "Stranger")])
        asyncio.run(bot.on_new_members(upd, ctx))
        check("other group: no welcome", len(msg.replies), 0)

        upd, msg = join_update(OTHER_GROUP, [User(BOT_ID, "Nethuki", is_bot=True)])
        asyncio.run(bot.on_new_members(upd, ctx))
        check("added to wrong group: one polite refusal", len(msg.replies), 1)
        check("refusal mentions the main group", "group" in msg.replies[0][1], True)

    with TempMemory() as mem, group_patch(WELCOME_ENABLED=False):
        bot._welcomed_recent.clear()
        ctx = Context()
        upd, msg = join_update(GROUP, [User(501, "Silent")])
        asyncio.run(bot.on_new_members(upd, ctx))
        check("WELCOME_ENABLED=false -> no welcome", len(msg.replies), 0)


def member_update(chat_id: int, user: User, old: str, new: str,
                  old_is_member=None, new_is_member=None):
    chat = Chat(chat_id)
    change = FakeChange(
        FakeMember(user, old, old_is_member),
        FakeMember(user, new, new_is_member),
    )
    upd = Update(chat, user)
    upd.chat_member = change
    return upd


def test_on_member_status() -> None:
    print("\nchat_member join updates (join requests / approved joins)")
    with TempMemory() as mem, group_patch():
        bot._welcomed_recent.clear()
        ctx = Context()
        mem.set_setting(welcome.KEY, welcome.dumps({
            "kind": "text", "file_id": "", "text": "Welcome {mention} ({name})",
            "buttons": [[["Site", "{site}"]]],
        }))

        upd = member_update(GROUP, User(601, "Nadee"), "left", "member")
        asyncio.run(bot.on_member_status(upd, ctx))
        check("greeted via send_message", len(ctx.bot.sent), 1)
        kind, chat_id, text, kwargs = ctx.bot.sent[0]
        check("sent as text", kind, "text")
        check("sent to the group", chat_id, GROUP)
        check("tags the member", 'tg://user?id=601' in text, True)
        check("sent as HTML", kwargs.get("parse_mode") is not None, True)
        check("buttons sent", kwargs.get("reply_markup") is not None, True)

        # GIF welcome through chat_member uses send_animation
        bot._welcomed_recent.clear()
        ctx_gif = Context()
        mem.set_setting(welcome.KEY, welcome.dumps({
            "kind": "animation", "file_id": "GIF9", "text": "Hey {mention}", "buttons": [],
        }))
        asyncio.run(bot.on_member_status(
            member_update(GROUP, User(604, "GifJoin"), "left", "member"), ctx_gif
        ))
        kind, chat_id, caption, kwargs = ctx_gif.bot.sent[0]
        check("GIF join sent as animation", kind, "animation")
        check("GIF join file id", kwargs.get("animation"), "GIF9")
        check("GIF join tagged", 'tg://user?id=604' in caption, True)

        # A normal join arrives as BOTH a service message and a chat_member
        # update when the bot is an admin: only one greeting may go out.
        bot._welcomed_recent.clear()
        mem.set_setting(welcome.KEY, welcome.dumps({
            "kind": "text", "file_id": "", "text": "Welcome {mention}", "buttons": [],
        }))
        ctx2 = Context()
        upd_msg, msg = join_update(GROUP, [User(602, "Both")])
        asyncio.run(bot.on_new_members(upd_msg, ctx2))
        upd_cm = member_update(GROUP, User(602, "Both"), "left", "member")
        asyncio.run(bot.on_member_status(upd_cm, ctx2))
        check("service message greeted once", len(msg.replies), 1)
        check("chat_member duplicate suppressed", len(ctx2.bot.sent), 0)

        # Reverse order: chat_member first, service message second.
        bot._welcomed_recent.clear()
        ctx3 = Context()
        upd_cm = member_update(GROUP, User(603, "Rev"), "left", "member")
        asyncio.run(bot.on_member_status(upd_cm, ctx3))
        upd_msg, msg3 = join_update(GROUP, [User(603, "Rev")])
        asyncio.run(bot.on_new_members(upd_msg, ctx3))
        check("chat_member greeted once", len(ctx3.bot.sent), 1)
        check("later service message suppressed", len(msg3.replies), 0)

        # Not-a-join transitions.
        for label, old, new, oim, nim in [
            ("member -> administrator", "member", "administrator", None, None),
            ("member -> member (profile edit)", "member", "member", None, None),
            ("left -> left", "left", "left", None, None),
            ("restricted(in) -> member", "restricted", "member", True, None),
            ("member -> kicked", "member", "kicked", None, None),
        ]:
            bot._welcomed_recent.clear()
            c = Context()
            asyncio.run(bot.on_member_status(
                member_update(GROUP, User(700, "X"), old, new, oim, nim), c
            ))
            check(f"no greeting: {label}", len(c.bot.sent), 0)

        # restricted without is_member -> member IS a join.
        bot._welcomed_recent.clear()
        c = Context()
        asyncio.run(bot.on_member_status(
            member_update(GROUP, User(701, "Restr"), "restricted", "member", False, None), c
        ))
        check("restricted(out) -> member is greeted", len(c.bot.sent), 1)

        # Bots are not greeted through chat_member.
        bot._welcomed_recent.clear()
        c = Context()
        asyncio.run(bot.on_member_status(
            member_update(GROUP, User(702, "Bot", is_bot=True), "left", "member"), c
        ))
        check("bot join via chat_member ignored", len(c.bot.sent), 0)

        # Wrong group is ignored.
        bot._welcomed_recent.clear()
        c = Context()
        asyncio.run(bot.on_member_status(
            member_update(OTHER_GROUP, User(703, "Y"), "left", "member"), c
        ))
        check("other group ignored", len(c.bot.sent), 0)

    with TempMemory() as mem, group_patch(WELCOME_ENABLED=False):
        bot._welcomed_recent.clear()
        c = Context()
        asyncio.run(bot.on_member_status(
            member_update(GROUP, User(704, "Z"), "left", "member"), c
        ))
        check("WELCOME_ENABLED=false -> no greeting", len(c.bot.sent), 0)


def test_registration() -> None:
    print("\nhandlers registered")
    app = bot.build_app()
    handlers = app.handlers[0]
    commands = {cmd for h in handlers for cmd in (getattr(h, "commands", None) or ())}
    for name in ("welcome", "setwelcome", "resetwelcome"):
        check(f"/{name} registered", name in commands, True)
    callbacks = [getattr(h.callback, "__wrapped__", h.callback).__name__ for h in handlers]
    check("join message handler registered", "on_new_members" in callbacks, True)
    check("chat_member handler registered", "on_member_status" in callbacks, True)


def main() -> None:
    test_memory_settings()
    test_parse_message()
    test_storage_roundtrip()
    test_render()
    test_setwelcome_reply()
    test_setwelcome_inline()
    test_resetwelcome()
    test_preview()
    test_on_new_members()
    test_on_member_status()
    test_registration()

    print(f"\n{_passed} passed, {_failed} failed")
    if _failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
