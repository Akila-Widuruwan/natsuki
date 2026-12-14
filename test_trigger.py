"""
Tests for name-trigger detection (TRIGGER_WORDS).

    python test_trigger.py

Two failure modes matter here and they pull in opposite directions:

  * Missed trigger - someone types "nethuki" and she stays silent, which looks
    like a broken bot. This is what the romanised spellings fix.
  * False trigger - a normal word contains the name ("anethuki", "nethuwa")
    and she answers a message that was never aimed at her. That burns quota
    and is more annoying than silence.

So the boundaries are enforced with lookarounds rather than \b: Sinhala
letters are word characters to Python's regex engine, which makes \b useless
around them.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import bot
import config

HERE = Path(__file__).resolve().parent
CORE = ("natsuki", "nethuki", "nethukii", "නෙතුකි", "නට්සුකි")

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


def test_config_loaded() -> None:
    print("\nconfigured trigger words")

    for word in ("nethuki", "nethukii", "nethu", "natsuki", "නෙතුකි"):
        check(f"'{word}' is configured", word in config.TRIGGER_WORDS, True)

    check("all stored lowercase", config.TRIGGER_WORDS, [w.lower() for w in config.TRIGGER_WORDS])
    check("latin list is non-empty", len(bot._ASCII_TRIGGERS) > 0, True)
    check("sinhala list is non-empty", len(bot._SINHALA_TRIGGERS) > 0, True)


def test_should_fire() -> None:
    print("\nnames that must wake her up")

    yes = [
        "nethuki",
        "Nethuki",
        "NETHUKI",
        "nethukii",
        "nethukiii",
        "nethukiiii",
        "nethu",
        "natsuki",
        "natsukii",
        "නෙතුකි",
        "නට්සුකි",
        "nethuki ඔයාට කොහොමද",
        "අද මොකද කරන්නේ nethuki",
        "ayyo nethukii mata udawwak",
        # Glued straight onto a Sinhala word with no space - \b would miss this.
        "ඔයාටnethuki",
        # Punctuation around the name.
        "nethuki, kohomada?",
        "(nethuki)",
    ]
    for text in yes:
        check(f"fires: {text!r}", bot._calls_name(text), True)


def test_should_not_fire() -> None:
    print("\nordinary words that must NOT wake her up")

    no = [
        "",
        "hello",
        "මොකද කරන්නේ",
        # A name inside a longer word.
        "anethuki",
        "xnethukix",
        "nethukist",
        # "nethuwa" = "without", extremely common in romanised Sinhala chat.
        "eka nethuwa kiyanna",
        "nethuwa",
        "nethuma",
        # Truncated: the final letter is required, so "nethuk" alone is out.
        "nethuk",
        "natsuk",
        # Different names that merely look similar.
        "natsume",
        "natsumi",
    ]
    for text in no:
        check(f"silent: {text!r}", bot._calls_name(text), False)


def test_strip_trigger() -> None:
    print("\nthe name is removed before the prompt reaches Gemini")

    cases = [
        ("nethuki ඔයාට කොහොමද", "ඔයාට කොහොමද"),
        ("nethukii mata udawwak", "mata udawwak"),
        ("Nethuki, kohomada?", "kohomada?"),
        ("නෙතුකි ඔයාට කොහොමද", "ඔයාට කොහොමද"),
        ("@Nethukii_bot kohomada", "kohomada"),
    ]
    for raw, want in cases:
        got = bot._strip_trigger(raw, "Nethukii_bot")
        check(f"stripped: {raw!r}", got, want)

    # Nothing left after stripping must fall back to the original text, so the
    # model never receives an empty prompt.
    check("name only -> keeps original", bot._strip_trigger("nethuki", "Nethukii_bot"), "nethuki")


def test_name_prefix() -> None:
    print("\n'Name:' prefix the model sometimes adds is removed")

    assert bot._NAME_PREFIX is not None
    cases = [
        ("Nethuki: ආයුබෝවන්", "ආයුබෝවන්"),
        ("nethukii - ආයුබෝවන්", "ආයුබෝවන්"),
        ("Natsuki: hi there", "hi there"),
        ("නෙතුකි: ආයුබෝවන්", "ආයුබෝවන්"),
    ]
    for raw, want in cases:
        check(f"prefix: {raw!r}", bot._NAME_PREFIX.sub("", raw), want)

    # A colon mid-sentence is content, not a prefix.
    body = "මම කිව්වා: එයා හොඳයි"
    check("mid-sentence colon kept", bot._NAME_PREFIX.sub("", body), body)


def test_env_cannot_remove_core_names() -> None:
    print("\na TRIGGER_WORDS value can add names but never remove the core ones")

    def load(value: str) -> list[str]:
        env = dict(os.environ, TRIGGER_WORDS=value)
        out = subprocess.run(
            [sys.executable, "-c", "import config, json; print(json.dumps(config.TRIGGER_WORDS))"],
            cwd=str(HERE),
            env=env,
            capture_output=True,
            text=True,
        )
        return json.loads(out.stdout.strip().splitlines()[-1])

    # The exact situation on the hosted copy: an old list that only knows
    # "natsuki" in Latin. The romanised names must survive it anyway.
    got = load("natsuki,නෙතුකි,නට්සුකි")
    check("stale env: nethuki still active", "nethuki" in got, True)
    check("stale env: nethukii still active", "nethukii" in got, True)
    check("stale env: sinhala still active", "නෙතුකි" in got, True)

    # Empty value: the optional extras go, the core stays.
    got = load("")
    check("empty env keeps the core names", set(CORE) <= set(got), True)
    check("empty env drops the optional 'nethu'", "nethu" in got, False)

    # A custom name is still honoured - the setting is additive, not ignored.
    got = load("nekobasu")
    check("extra name honoured", "nekobasu" in got, True)
    check("extra name does not replace core", "nethuki" in got, True)


def main() -> None:
    test_config_loaded()
    test_should_fire()
    test_should_not_fire()
    test_strip_trigger()
    test_name_prefix()
    test_env_cannot_remove_core_names()

    print(f"\n{_passed} passed, {_failed} failed")
    if _failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
