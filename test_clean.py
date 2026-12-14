"""Sanity checks for output cleanup. Run: python test_clean.py"""
import random

import bot
import anilanka
import stickers

KAOMOJI = ["(^_^)", "(｡•̀ᴗ-)✧", "(≧◡≦)", "(´｡• ᵕ •｡`)"]

LEAKS = [
    "ඉක්මනටම දානවා bận!",
    "اولට site එකට ගිහින්",
    "हिंदी වචන එකතු",
    "สวัสดี ආයුබෝවන්",
    "မင်္ဂလာပါ ආයුබෝවන්",
]

# Foreign text glued straight onto a Sinhala word must not take the Sinhala
# word with it - we want "පුළුවන්!" back, not an empty line.
GLUED = [
    ("ඉල්ලන්නත් පුළුවන්んですよね!", "පුළුවන්"),
    ("හරි හරි怖い", "හරි හරි"),
]

KEEP = [
    "මම හරි සතුටින් ඉන්නවා 😄 One Piece එක පට්ට",
    "https://anilanka.netlify.app/search?q=One%20Piece",
    "Kimi no Na wa කියන anime එක බලන්න",
    "ටිකක් ඉන්න... මම බලන්නම්!",
]

# The persona forbids CJK/kana outright, so these must be scrubbed too.
SCRUB_SCRIPTS = [
    "君の名は කියන anime එක",
    "ナルト බැලුවද",
    "진격의거인 බැලුවද",
]


# Buddy-slang must go; blunt imperatives must soften.
DESLANG = [
    ("අම්මෝ මචං මම හොඳට ඉන්නවා", "අම්මෝ මම හොඳට ඉන්නවා"),
    ("හරි බන්, බලන්නම්", "හරි, බලන්නම්"),
    ("මට පුළුවන් බං", "මට පුළුවන්"),
    ("අඩෝ ඒක නියමයි", "අනේ ඒක නියමයි"),
    ("ටිකක් කාපන්", "ටිකක් කන්නකෝ"),
    ("වතුර බීපන්", "වතුර බොන්නකෝ"),
    ("ඒක බලාපන්!", "ඒක බලන්නකෝ!"),
    ("මට කියාපන්", "මට කියන්නකෝ"),
    ("එකක් එවපන්", "එකක් එවන්නකෝ"),
    ("මේක කරපන්", "මේක කරන්නකෝ"),
]

# Real words that merely start with a banned syllable must survive.
DESLANG_SAFE = [
    "බංකුවේ ඉන්නවා",
    "බන්දනී ගැන කතා කරමු",
    "අඹ බඳින්න ඕන",
    "ඔයාට කොහොමද",
    "ඒක නම් නියමයි",
]


def main() -> int:
    fails = 0

    print("kaomoji must survive _tidy")
    for k in KAOMOJI:
        text = f"ඒක නම් පට්ට {k}"
        out = bot._tidy(text)
        ok = out == text
        fails += 0 if ok else 1
        print(f"  {'OK    ' if ok else 'BROKEN'} {k!r} -> {out!r}")

    print("\nforeign leakage must be removed")
    for text in LEAKS:
        out = bot._tidy(text)
        ok = not bot._FOREIGN_TOKEN.search(out) and out.strip() != ""
        fails += 0 if ok else 1
        print(f"  {'OK    ' if ok else 'BROKEN'} {text!r} -> {out!r}")

    print("\nglued foreign text must not eat the Sinhala word")
    for text, must_contain in GLUED:
        out = bot._tidy(text)
        ok = must_contain in out and not bot._FOREIGN_TOKEN.search(out)
        fails += 0 if ok else 1
        print(f"  {'OK    ' if ok else 'BROKEN'} {text!r} -> {out!r}")

    print("\nCJK / kana must be scrubbed (persona says romaji only)")
    for text in SCRUB_SCRIPTS:
        out = bot._tidy(text)
        ok = not bot._FOREIGN_TOKEN.search(out)
        fails += 0 if ok else 1
        print(f"  {'OK    ' if ok else 'BROKEN'} {text!r} -> {out!r}")

    print("\nlegitimate content must be untouched")
    for text in KEEP:
        out = bot._tidy(text)
        ok = out == text
        fails += 0 if ok else 1
        print(f"  {'OK    ' if ok else 'BROKEN'} {text!r}")

    print("\nwelcome templates must be free of foreign scripts")
    for i, tpl in enumerate(anilanka._WELCOMES):
        ok = not bot._FOREIGN_TOKEN.search(tpl)
        fails += 0 if ok else 1
        print(f"  {'OK    ' if ok else 'BROKEN'} template {i}")
    ok = not bot._FOREIGN_TOKEN.search(anilanka._BOT_ADDED)
    fails += 0 if ok else 1
    print(f"  {'OK    ' if ok else 'BROKEN'} bot-added template")

    print("\nsticker tag must never reach the user")
    tag_cases = [
        ("ඒක පට්ට 😄\n[[sticker:😅]]", "ඒක පට්ට 😄", "😅"),
        ("හරි!\n[[sticker: 😭]]", "හරි!", "😭"),
        ("[[sticker:😂]]", "", "😂"),
        ("ටැග් නැති උත්තරයක්", "ටැග් නැති උත්තරයක්", None),
        # malformed: model forgot the closing brackets
        ("අවුල් tag [[sticker:", "අවුල් tag", None),
    ]
    for raw, want_text, want_emoji in tag_cases:
        got_text, got_emoji = stickers.split_tag(raw)
        ok = got_text == want_text and got_emoji == want_emoji
        fails += 0 if ok else 1
        print(
            f"  {'OK    ' if ok else 'BROKEN'} {raw!r} -> "
            f"text={got_text!r} emoji={got_emoji!r}"
        )

    print("\nsticker request detection")
    for text, expected in [
        ("sticker ekak ewanna", True),
        ("ස්ටිකර් එකක් දාන්න", True),
        ("send a sticker", True),
        ("hi natsuki kohomada", False),
        ("site eke anime ekak thiyenawada", False),
    ]:
        ok = stickers.is_requested(text) is expected
        fails += 0 if ok else 1
        print(f"  {'OK    ' if ok else 'BROKEN'} {text!r} -> {expected}")

    print("\nbuddy-slang must go, imperatives must soften")
    # Pin the -කෝ variation to "always keep" so this section tests the
    # replacement itself, not the random softening that runs afterwards.
    original_keep = bot._SOFT_KO_KEEP
    bot._SOFT_KO_KEEP = 1.0
    try:
        for raw, want in DESLANG:
            out = bot._tidy(raw)
            ok = out == want
            fails += 0 if ok else 1
            print(f"  {'OK    ' if ok else 'BROKEN'} {raw!r} -> {out!r}")
    finally:
        bot._SOFT_KO_KEEP = original_keep

    print("\nreal words starting with a banned syllable must survive")
    for raw in DESLANG_SAFE:
        out = bot._tidy(raw)
        ok = out == raw
        fails += 0 if ok else 1
        print(f"  {'OK    ' if ok else 'BROKEN'} {raw!r} -> {out!r}")

    print("\n'-න්නකෝ' must never repeat within one reply")
    worst = "කන්නකෝ බොන්නකෝ යන්නකෝ එන්නකෝ ඉන්නකෝ"
    random.seed(1)
    for _ in range(200):
        out = bot._limit_soft_ko(worst)
        if out.count("න්නකෝ") > 1:
            fails += 1
            print(f"  BROKEN {out!r}")
            break
    else:
        print("  OK     200 runs, never more than one")

    print("\n'-න්නකෝ' must not appear on every reply (needs variety)")
    random.seed(2)
    kept = sum(
        1 for _ in range(400) if "න්නකෝ" in bot._limit_soft_ko("ටිකක් ඉන්නකෝ")
    )
    rate = kept / 400
    ok = 0.25 <= rate <= 0.65
    fails += 0 if ok else 1
    print(f"  {'OK    ' if ok else 'BROKEN'} kept {rate:.0%} of single occurrences")

    print("\nstripping '-කෝ' must leave valid Sinhala")
    random.seed(3)
    for word, stem in [("කන්නකෝ", "කන්න"), ("යන්නකෝ", "යන්න"), ("ඉන්නකෝ", "ඉන්න")]:
        out = bot._limit_soft_ko(word)
        ok = out in (word, stem)
        fails += 0 if ok else 1
        print(f"  {'OK    ' if ok else 'BROKEN'} {word!r} -> {out!r}")

    print("\n" + ("ALL PASS" if fails == 0 else f"{fails} FAILURES"))
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
