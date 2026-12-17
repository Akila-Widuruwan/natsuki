"""
Tests for welcome messages: greeting new members and the admin commands that
edit the welcome text.

    python test_welcome.py

No network, no real Telegram: messages, the bot and member updates are fakes.
The things worth protecting:

  * a join must be greeted exactly once, even when Telegram reports it twice
    (new_chat_members service message + chat_member update)
  * the admin's custom text is plain text and must never inject HTML, while
    the {mention} tag stays real HTML
  * only admins can change or reset the welcome
"""

from __future__ import annotations

import asyncio
import html
import tempfile
from pathlib import Path

import anilanka
import bot
import config
import memory as memory_mod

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


class FakeMessage:
    def __init__(self, chat: Chat, text: str = "", message_id: int = 1) -> None:
        self.chat = chat
        self.chat_id = chat.id
        self.text = text
        self.message_id = message_id
        self.new_chat_members = []
        self.replies: list[tuple[str, dict]] = []

    async def reply_text(self, text, **kwargs):
        self.replies.append((text, kwargs))
        return FakeMessage(self.chat, text)


class FakeBot:
    id = BOT_ID
    username = "Nethukii_bot"

    def __init__(self) -> None:
        self.sent: list[tuple[int, str, dict]] = []

    async def send_message(self, chat_id=None, text="", **kwargs):
        self.sent.append((chat_id, text, kwargs))
        return FakeMessage(Chat(chat_id), text)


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


# --------------------------------------------------------------------------
# memory settings
# --------------------------------------------------------------------------
def test_memory_settings() -> None:
    print("\nsettings survive in the memory DB")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "s.db"
        mem = memory_mod.Memory(path)
        check("missing setting -> default", mem.get_setting("welcome_template"), "")
        check("missing setting -> custom default", mem.get_setting("x", "fallback"), "fallback")
        mem.set_setting("welcome_template", "first")
        check("set then get", mem.get_setting("welcome_template"), "first")
        mem.set_setting("welcome_template", "second")
        check("overwrite", mem.get_setting("welcome_template"), "second")
        mem.close()

        again = memory_mod.Memory(path)
        check("persisted after reopen", again.get_setting("welcome_template"), "second")
        check("delete returns True", again.delete_setting("welcome_template"), True)
        check("delete removes it", again.get_setting("welcome_template"), "")
        check("delete again returns False", again.delete_setting("welcome_template"), False)
        again.close()

    # /reset clears messages only - a custom welcome must survive it.
    with TempMemory() as mem:
        mem.set_setting("welcome_template", "keep me")
        mem.clear(GROUP)
        check("clear(messages) keeps settings", mem.get_setting("welcome_template"), "keep me")


# --------------------------------------------------------------------------
# template filling
# --------------------------------------------------------------------------
def test_custom_template_fill() -> None:
    print("\ncustom welcome template filling")
    mention = '<a href="tg://user?id=7">Akila</a>'

    out = anilanka.welcome_text(
        mention=mention, chat_title="AniLanka", bot_username="Nethukii_bot",
        custom="{name}, ආයුබෝවන්! {chat} එකට සාදරයෙන් පිළිගන්නවා 🌸",
        name="Akila",
    )
    check("missing {mention} is prepended", out.startswith(mention + "\n\n"), True)
    check("{name} filled", "Akila, ආයුබෝවන්!" in out, True)
    check("{chat} filled", "AniLanka එකට" in out, True)
    check("no raw tokens left", "{" in out, False)

    out = anilanka.welcome_text(
        mention=mention, chat_title="AniLanka", bot_username="Nethukii_bot",
        custom="Hi {mention} - {site} | {channel} | {bot_mention} | {credit}",
        name="Akila",
    )
    check("explicit {mention} stays in place", out.startswith("Hi " + mention), True)
    check("mention is not added twice", out.count("tg://user?id=7"), 1)
    check("{site} filled", anilanka.SITE_URL in out, True)
    check("{channel} filled", anilanka.CHANNEL_URL in out, True)
    check("{bot_mention} filled", "@Nethukii_bot" in out, True)
    check("{credit} filled", anilanka.CREDIT_LINE in out, True)

    out = anilanka.welcome_text(
        mention=mention, chat_title="AniLanka", bot_username="",
        custom="Hello {bot_mention}", name="Akila",
    )
    check("no username -> නෙතුකි", "නෙතුකි" in out, True)

    out = anilanka.welcome_text(
        mention=mention, chat_title="AniLanka", bot_username="Nethukii_bot",
        custom="<b>Hi</b> & {name} {unknown}", name="A<B>",
    )
    check("admin HTML is escaped", "&lt;b&gt;Hi&lt;/b&gt; &amp;" in out, True)
    check("member name is escaped", "A&lt;B&gt;" in out, True)
    check("raw <b> never sent", "<b>" in out, False)
    check("real mention link still HTML", mention in out, True)
    check("unknown token left literal", "{unknown}" in out, True)

    out = anilanka.welcome_text(
        mention=mention, chat_title="AniLanka", bot_username="Nethukii_bot",
        custom="Hello {name}", name="",
    )
    check("empty name falls back to මිතුරා", "Hello මිතුරා" in out, True)

    builtins = [
        t.format(
            mention=mention, chat="AniLanka", bot_mention="@Nethukii_bot",
            site=anilanka.SITE_URL, channel=anilanka.CHANNEL_URL,
            credit=anilanka.CREDIT_LINE,
        )
        for t in anilanka._WELCOMES
    ]
    picks = [
        anilanka.welcome_text(mention=mention, chat_title="AniLanka",
                              bot_username="Nethukii_bot")
        for _ in range(30)
    ]
    check("no custom -> built-in templates", all(p in builtins for p in picks), True)
    check("built-ins vary", len(set(picks)) >= 2, True)


# --------------------------------------------------------------------------
# /setwelcome, /resetwelcome, /welcome
# --------------------------------------------------------------------------
def admin_update(text: str, chat_id: int = GROUP, user_id: int = ADMIN, name: str = "Akila"):
    chat = Chat(chat_id)
    user = User(user_id, name)
    msg = FakeMessage(chat, text)
    return Update(chat, user, msg), msg


def test_setwelcome() -> None:
    print("\n/setwelcome")
    with TempMemory() as mem, group_patch():
        ctx = Context()
        upd, msg = admin_update("/setwelcome {mention} hello {name}")
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("template saved", mem.get_setting(bot.WELCOME_KEY), "{mention} hello {name}")
        check("one confirmation sent", len(msg.replies), 1)
        text, kwargs = msg.replies[0]
        check("confirmation is HTML", kwargs.get("parse_mode") is not None, True)
        check("confirmation says saved", "save" in text, True)
        check("preview tags the admin", f'tg://user?id={ADMIN}' in text, True)
        check("preview fills {name}", "hello Akila" in text, True)

        # command addressed to the bot explicitly
        upd, msg = admin_update("/setwelcome@Nethukii_bot just hi")
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("@bot command form saves body", mem.get_setting(bot.WELCOME_KEY), "just hi")

        # multi-line body keeps its newlines
        upd, msg = admin_update("/setwelcome line one\nline two\nline three")
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("multiline saved intact", mem.get_setting(bot.WELCOME_KEY),
              "line one\nline two\nline three")
        check("multiline preview shows lines", "line two" in msg.replies[0][0], True)

        # plain text stays plain: HTML in the admin text is escaped in the preview
        upd, msg = admin_update("/setwelcome <b>bold</b> & stuff")
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("HTML escaped in preview", "&lt;b&gt;bold&lt;/b&gt; &amp; stuff" in msg.replies[0][0], True)
        check("raw HTML not sent", "<b>" in msg.replies[0][0], False)

    print("\n/setwelcome validation")
    with TempMemory() as mem, group_patch():
        ctx = Context()
        upd, msg = admin_update("/setwelcome")
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("no text -> nothing saved", mem.get_setting(bot.WELCOME_KEY), "")
        help_text = msg.replies[0][0]
        check("help mentions usage", "/setwelcome" in help_text, True)
        check("help lists {mention}", "{mention}" in help_text, True)
        check("help lists {name}", "{name}" in help_text, True)
        check("help lists /resetwelcome", "/resetwelcome" in help_text, True)
        check("help lists /welcome", "/welcome" in help_text, True)

        upd, msg = admin_update("/setwelcome   ")
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("blank body -> help", "/setwelcome" in msg.replies[0][0], True)

        long_text = "/setwelcome " + "x" * (bot.WELCOME_MAX_LEN + 5)
        upd, msg = admin_update(long_text)
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("too long -> rejected", mem.get_setting(bot.WELCOME_KEY), "")
        check("too long -> explains limit", str(bot.WELCOME_MAX_LEN) in msg.replies[0][0], True)

        # non-admins cannot set it
        upd, msg = admin_update("/setwelcome hacked", user_id=RANDOM_USER)
        asyncio.run(bot.cmd_setwelcome(upd, ctx))
        check("non-admin ignored", mem.get_setting(bot.WELCOME_KEY), "")
        check("non-admin gets no reply", len(msg.replies), 0)


def test_resetwelcome() -> None:
    print("\n/resetwelcome")
    with TempMemory() as mem, group_patch():
        ctx = Context()
        mem.set_setting(bot.WELCOME_KEY, "custom")
        upd, msg = admin_update("/resetwelcome")
        asyncio.run(bot.cmd_resetwelcome(upd, ctx))
        check("custom template removed", mem.get_setting(bot.WELCOME_KEY), "")
        check("reply confirms default", "default" in msg.replies[0][0], True)

        upd, msg = admin_update("/resetwelcome")
        asyncio.run(bot.cmd_resetwelcome(upd, ctx))
        check("second reset says none set", "default" in msg.replies[0][0], True)

        mem.set_setting(bot.WELCOME_KEY, "custom")
        upd, msg = admin_update("/resetwelcome", user_id=RANDOM_USER)
        asyncio.run(bot.cmd_resetwelcome(upd, ctx))
        check("non-admin cannot reset", mem.get_setting(bot.WELCOME_KEY), "custom")
        check("non-admin gets no reply", len(msg.replies), 0)


def test_preview() -> None:
    print("\n/welcome preview")
    with TempMemory() as mem, group_patch():
        ctx = Context()
        upd, msg = admin_update("/welcome")
        asyncio.run(bot.cmd_welcome(upd, ctx))
        text = msg.replies[0][0]
        check("default preview header", "preview (default)" in text, True)
        check("preview tags the admin", f'tg://user?id={ADMIN}' in text, True)
        check("preview shows edit hints", "/setwelcome" in text and "/resetwelcome" in text, True)

        mem.set_setting(bot.WELCOME_KEY, "Custom {mention} welcome")
        upd, msg = admin_update("/welcome")
        asyncio.run(bot.cmd_welcome(upd, ctx))
        text = msg.replies[0][0]
        check("custom preview header", "preview (custom)" in text, True)
        check("custom preview content", "Custom " in text and "welcome" in text, True)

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
    print("\nnew_chat_members greeting")
    with TempMemory() as mem, group_patch():
        bot._welcomed_recent.clear()
        ctx = Context()
        mem.set_setting(bot.WELCOME_KEY, "Hi {mention} ({name}) at {chat}")

        upd, msg = join_update(GROUP, [User(101, "Nimal")])
        asyncio.run(bot.on_new_members(upd, ctx))
        check("greeted once", len(msg.replies), 1)
        text, kwargs = msg.replies[0]
        check("uses custom template", text.startswith("Hi "), True)
        check("tags the new member", 'tg://user?id=101' in text, True)
        check("uses member name", "Nimal" in text, True)
        check("sent as HTML", kwargs.get("parse_mode") is not None, True)
        check("does not quote the service message", kwargs.get("do_quote"), False)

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
        text3 = msg3.replies[0][0]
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
        check("intro is the bot-added text", "හායි හායි" in msg6.replies[0][0], True)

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
        check("refusal mentions the main group", "group" in msg.replies[0][0], True)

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
        mem.set_setting(bot.WELCOME_KEY, "Welcome {mention} ({name})")

        upd = member_update(GROUP, User(601, "Nadee"), "left", "member")
        asyncio.run(bot.on_member_status(upd, ctx))
        check("greeted via send_message", len(ctx.bot.sent), 1)
        chat_id, text, kwargs = ctx.bot.sent[0]
        check("sent to the group", chat_id, GROUP)
        check("tags the member", 'tg://user?id=601' in text, True)
        check("custom template used", text.startswith("Welcome "), True)
        check("sent as HTML", kwargs.get("parse_mode") is not None, True)

        # A normal join arrives as BOTH a service message and a chat_member
        # update when the bot is an admin: only one greeting may go out.
        bot._welcomed_recent.clear()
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
    test_custom_template_fill()
    test_setwelcome()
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
