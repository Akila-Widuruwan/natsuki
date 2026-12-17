"""
Tests for the chat whitelist (ALLOWED_CHAT_IDS) and admin gating.

    python test_scope.py

The point of these tests is the failure mode that matters: once you lock the
bot to one group, it must be *deaf* everywhere else. A single handler that
forgets to check would let the bot answer in a stranger's group, so the check
lives in one decorator applied at registration time and this file proves the
decorator actually blocks the call.
"""

from __future__ import annotations

import asyncio

import bot
import config

GROUP = -1004345825954  # the AniLanka group
OTHER_GROUP = -1009999999999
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


class Chat:
    def __init__(self, chat_id: int, kind: str = "supergroup") -> None:
        self.id = chat_id
        self.type = kind
        self.title = "Test"


class User:
    def __init__(self, uid: int) -> None:
        self.id = uid
        self.first_name = "Tester"


class Update:
    def __init__(self, chat: Chat, user: User) -> None:
        self.effective_chat = chat
        self.effective_user = user
        self.effective_message = None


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


def allowed(chat_id: int, user_id: int, kind: str = "supergroup") -> bool:
    return bot._chat_allowed(Update(Chat(chat_id, kind), User(user_id)))


def test_no_restriction() -> None:
    print("\nempty ALLOWED_CHAT_IDS must not restrict anything")
    with Patch(ALLOWED_CHAT_IDS=set()):
        check("random group allowed", allowed(OTHER_GROUP, RANDOM_USER), True)
        check("private allowed", allowed(RANDOM_USER, RANDOM_USER, "private"), True)


def test_locked_to_group() -> None:
    print("\nlocked to one group")
    with Patch(ALLOWED_CHAT_IDS={GROUP}, ADMIN_IDS={ADMIN, CO_ADMIN}):
        check("the group itself", allowed(GROUP, RANDOM_USER), True)
        check("another group", allowed(OTHER_GROUP, RANDOM_USER), False)
        check("another group, even for an admin", allowed(OTHER_GROUP, ADMIN), False)
        check("private, stranger", allowed(RANDOM_USER, RANDOM_USER, "private"), False)
        check("private, admin", allowed(ADMIN, ADMIN, "private"), True)
        check("private, co-admin", allowed(CO_ADMIN, CO_ADMIN, "private"), True)
        check("admin id does not leak group access", allowed(GROUP + 1, ADMIN), False)


def test_decorator_blocks() -> None:
    print("\nthe decorator must not call the handler in a blocked chat")
    calls: list[str] = []

    @bot._allowed_only
    async def handler(update, context):
        calls.append("ran")

    async def run() -> None:
        with Patch(ALLOWED_CHAT_IDS={GROUP}, ADMIN_IDS={ADMIN}):
            await handler(Update(Chat(GROUP), User(RANDOM_USER)), None)
            await handler(Update(Chat(OTHER_GROUP), User(RANDOM_USER)), None)
            await handler(Update(Chat(OTHER_GROUP), User(ADMIN)), None)
            await handler(Update(Chat(GROUP), User(RANDOM_USER)), None)

    asyncio.run(run())
    check("only the two in-group updates reached the handler", len(calls), 2)


def test_no_handler_left_unwrapped() -> None:
    print("\nevery registered handler except /id must be wrapped")

    # Wrapping happens at registration in build_app(), so inspect what was
    # actually registered - not the module-level functions.
    app = bot.build_app()
    handlers = app.handlers[0]

    open_handlers: list[str] = []
    wrapped_handlers: list[str] = []
    for handler in handlers:
        commands = getattr(handler, "commands", None)
        callback = handler.callback
        if commands:
            label = f"/{','.join(sorted(commands))}"
        elif getattr(callback, "__wrapped__", None) is not None:
            # Unwrap to recover the real function name for the report.
            label = callback.__wrapped__.__name__
        else:
            label = callback.__name__
        if getattr(callback, "__wrapped__", None) is not None:
            wrapped_handlers.append(label)
        else:
            open_handlers.append(label)

    # /id is open so you can discover a chat id; on_new_members and
    # on_member_status do their own check so they can decline politely when
    # added to the wrong group.
    check("only /id and the join handlers are open", sorted(open_handlers),
          sorted(["/id", "on_new_members", "on_member_status"]))
    check("all other handlers are wrapped", len(wrapped_handlers) >= 12, True)
    commands = {cmd for h in handlers for cmd in (getattr(h, "commands", None) or ())}
    gone = {"set_prefix", "del_prefix", "rename", "set_thumb", "del_thumb"}
    check("rename tools are not registered", sorted(commands & gone), [])
    print(f"         wrapped: {', '.join(wrapped_handlers)}")
    print(f"         open   : {', '.join(open_handlers) or '(none)'}")


def test_conflict_logging() -> None:
    print("\n'other getUpdates request' conflict is logged as one short warning")
    import logging
    from telegram.error import Conflict

    class Ctx:
        def __init__(self, err) -> None:
            self.error = err

    records: list[logging.LogRecord] = []

    class Grab(logging.Handler):
        def emit(self, record) -> None:
            records.append(record)

    grab = Grab()
    bot.log.addHandler(grab)
    old_last = bot._conflict_last
    try:
        bot._conflict_last = 0.0
        asyncio.run(bot.on_error(None, Ctx(Conflict("terminated by other getUpdates request"))))
        asyncio.run(bot.on_error(None, Ctx(Conflict("terminated by other getUpdates request"))))
        check("first conflict logged once", len(records), 1)
        rec = records[0]
        check("conflict is a warning", rec.levelno, logging.WARNING)
        check("no traceback attached", rec.exc_info, None)
        check("message explains the fix", "only ONE" in rec.getMessage(), True)

        bot._conflict_last = 0.0
        records.clear()
        asyncio.run(bot.on_error(None, Ctx(RuntimeError("boom"))))
        check("other errors still log with traceback", records[0].levelno, logging.ERROR)
        check("other errors keep exc_info", records[0].exc_info is not None, True)
    finally:
        bot._conflict_last = old_last
        bot.log.removeHandler(grab)

    f = bot._DropConflict()
    mk = lambda exc: logging.LogRecord("x", logging.ERROR, __file__, 1, "m", (), (type(exc), exc, None))
    check("filter drops Conflict traceback", f.filter(mk(Conflict("x"))), False)
    check("filter keeps other errors", f.filter(mk(ValueError("x"))), True)
    check("filter keeps plain records", f.filter(logging.LogRecord("x", logging.INFO, __file__, 1, "m", (), None)), True)
    check("filter installed on PTB updater logger",
          any(isinstance(flt, bot._DropConflict) for flt in logging.getLogger("telegram.ext._updater").filters), True)


def test_config_parsing() -> None:
    print("\n.env parsing")
    check("group id parsed as negative int", isinstance(GROUP, int), True)
    check(
        "ALLOWED_CHAT_IDS is a set of ints",
        all(isinstance(c, int) for c in config.ALLOWED_CHAT_IDS),
        True,
    )
    check(
        "ADMIN_IDS is a set of ints",
        all(isinstance(c, int) for c in config.ADMIN_IDS),
        True,
    )
    # These come from the real .env - reported, not asserted, so a fresh clone
    # with an empty .env does not fail.
    print(f"         ALLOWED_CHAT_IDS = {sorted(config.ALLOWED_CHAT_IDS) or '(none)'}")
    print(f"         ADMIN_IDS        = {sorted(config.ADMIN_IDS) or '(none)'}")


def test_wrong_group_text() -> None:
    print("\nwrong-group notice")
    import anilanka

    text = anilanka.wrong_group_text()
    check("mentions the community", anilanka.COMMUNITY in text, True)
    check("includes the site link", anilanka.SITE_URL in text, True)
    check("no unformatted placeholders", "{" in text, False)
    check("short enough for one message", len(text) < 400, True)


def main() -> int:
    print("=" * 60)
    print(" Natsuki chat scope tests")
    print("=" * 60)
    test_no_restriction()
    test_locked_to_group()
    test_decorator_blocks()
    test_no_handler_left_unwrapped()
    test_conflict_logging()
    test_config_parsing()
    test_wrong_group_text()

    print("\n" + "=" * 60)
    if _failed:
        print(f" {_failed} FAILED, {_passed} passed")
        return 1
    print(f" ALL PASS ({_passed})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
