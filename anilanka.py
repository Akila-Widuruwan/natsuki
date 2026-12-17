"""
Everything Natsuki knows about AniLanka, plus the welcome messages.

The bot has no database access, so it must never guess whether a specific anime
is on the site. This module gives it accurate, stable facts (pages, features,
how-to steps) and the site link, and the persona tells it to send people to
search rather than invent an answer.

Branding lives here too, so "made by AniLanka Community" appears everywhere
from one place.
"""

from __future__ import annotations

import html
import random

import config

# --------------------------------------------------------------------------
# Branding
# --------------------------------------------------------------------------
SITE_NAME = "AniLanka"
COMMUNITY = "AniLanka Community"
SITE_URL = config.SITE_URL
CHANNEL_URL = config.CHANNEL_URL
CHANNEL_HANDLE = "@AniLankaMain"

CREDIT_LINE = f"made with 💕 by {COMMUNITY}"
CREDIT_SHORT = f"by {COMMUNITY}"


# --------------------------------------------------------------------------
# Knowledge given to the model
# --------------------------------------------------------------------------
# Written in English for precision. The persona instructs the model to always
# answer in Sinhala regardless of the language these facts are written in.
KNOWLEDGE = f"""
=== ABOUT {SITE_NAME} ===
{SITE_NAME} is a free anime streaming site built for Sri Lankan anime fans.
Site: {SITE_URL}
Telegram channel: {CHANNEL_HANDLE} ({CHANNEL_URL}) - new episode announcements.
The bot, this group, and the site are all run by the {COMMUNITY}.

What it offers:
- Free HD anime streaming, no subscription.
- Sinhala and English subtitles.
- Airing anime (new episodes added as they come out), completed series, and movies.
- Browse by genre, Top 10 series today, Top 10 movies today, Latest Anime Library.

=== PAGES ===
Home                /                        hero banner, Continue Watching, Latest Episode,
                                             Airing Now, Completed Anime, Top 10 series and movies,
                                             Browse by genre, Anime Movies.
Search              /search?q=TITLE          search by English, romaji, or native title.
Anime page          /anime/ID                poster, synopsis, score, year, status, quality badges,
                                             season selector, episode list, trailer, related anime,
                                             and a comment section.
Watch page          /anime/ID/watch           video player with an episode sidebar.
My List             /my-list                 anime saved with the "Add to List" bookmark.
Continue Watching   on the home page          resumes whatever you were watching.
Request an anime    /request                 request a title that is not on the site yet.
Sign in             /login                   Google sign-in, needed to sync across devices.
Staff panel         /staff                   for staff only.

=== HOW TO ===
Watch something:
  Search or browse -> open the anime -> pick an episode -> press play.
Save an anime:
  Open any anime and press "Add to List". It appears under My List.
Sync between phone and laptop:
  Sign in with Google at /login. Without signing in, the list stays on that device only.
Pick up where you left off:
  Continue Watching on the home page remembers your last episode.
Request an anime that is missing:
  Go to /request, search the title, and submit. Other members can request the same
  title too, and the most-requested ones get added sooner. You can follow the status
  of your request on the same page.
Report a broken episode or a wrong subtitle:
  Tell the admins in this group or on the channel {CHANNEL_HANDLE}.

=== IMPORTANT LIMITS ===
You cannot see the site's catalogue on your own. Never guess whether a title is
on {SITE_NAME}, and never invent an episode count or a release date.
When someone asks about a specific title - whether it is on the site OR about
the anime itself (story, characters, rating, is it good) - emit the [[site:Title]]
tag described in the persona (include the season number if they named one). When
they ask which anime of a genre are on the site, emit [[genre:Genre]]. The bot
then runs a live search of {SITE_NAME} and sends the real result back in a
"SITE LOOKUP RESULT" or "GENRE LOOKUP RESULT" block. Answer from that block
only for what is ON the site: it is the same data members see on the site. For
the anime itself you may also use your own knowledge (premise, characters,
studio, rating/reception, similar titles) - the user is not limited to the site,
and the anime's banner image and page button come with the reply automatically.

When someone asks for the subtitles of an anime, emit the subtitle tag from the
persona: [[sub:Title | S<season> | E<episode> | <language>]] (use "-" for a
season, episode or language they did not name). The bot searches the subtitle
channel and sends the matching file(s) with a "SUBTITLE LOOKUP RESULT" block.
The file is attached to your reply - never promise a subtitle that is not in
that result block, and never paste the channel link into your text (it is a
button).
A subtitle request is NOT a site question: never reply that "the site shows
subtitles with the video and gives no separate files", and never emit
[[site:...]] for it. The separate subtitle files exist in the channel and the
bot delivers them - always emit the [[sub:...]] tag instead.
"""


def site_prompt_block() -> str:
    return KNOWLEDGE


# --------------------------------------------------------------------------
# Welcome messages
# --------------------------------------------------------------------------
_WELCOMES = [
    (
        "අම්මෝ අලුත් කෙනෙක් ආවා! 🥳🌸\n\n"
        "{mention} ඔයාව {chat} එකට ආයුබෝවන්!\n\n"
        "මම {bot_mention}, මේ ගෙදර anime පිස්සු පොඩි කෙල්ල 😊\n"
        "මෙතන අපි anime, manga, seasonal episodes ගැන කතා කරනවා. අලුත් episodes එන "
        "ගමන් මෙතන දානවා.\n\n"
        "ඔයාට මොනවා හරි ඕන නම් මාව mention කරන්න — මම ඉන්නවා! 💕\n"
        "අලුත් anime බලන්න: {site}\n\n"
        "<i>{credit}</i>"
    ),
    (
        "හුබ්බා! අලුත් මිතුරෙක්! (≧◡≦) 🌸\n\n"
        "{mention} — {chat} එකට සුබ පැමිණීම්!\n\n"
        "මම {bot_mention}. මට සිංහලෙන් කතා කරන්න පුළුවන්, anime ගැන ඕන දෙයක් අහන්න පුළුවන් ✨\n\n"
        "මුලින්ම මේක කරන්නකෝ:\n"
        "• anime එකක් බලන්න → {site}\n"
        "• බලන්න ඕන එකක් නැත්නම් request කරන්න → {site}/request\n"
        "• අලුත් episodes දැනගන්න → {channel}\n\n"
        "<i>{credit}</i>"
    ),
    (
        "අනේ ලස්සන පොඩි මෙම්බර් කෙනෙක්! 🥺💖\n\n"
        "{mention} ඔයාව {chat} එකට warmly welcome කරනවා!\n\n"
        "මම {bot_mention} — මේ group එකේ anime පිස්සු කෙල්ල. ඔයාට anime recommendation, "
        "site එක ගැන උදව්, නැත්නම් නිකම් කතා කරන්නත් පුළුවන් 😄\n\n"
        "ඔයාගේ favourite anime එක මොකක්ද? මට කියන්නකෝ 🌸\n\n"
        "{site} • {channel}\n"
        "<i>{credit}</i>"
    ),
]

_BOT_ADDED = (
    "හායි හායි! 🌸 මම {bot_mention} — {credit}.\n\n"
    "මට සිංහලෙන් කතා කරන්න පුළුවන්. මාව @mention කරන්න, මගේ message එකකට reply කරන්න, "
    "නැත්නම් \"නෙතුකි\" කියලා කතා කරන්න.\n\n"
    "AniLanka site එක ගැන ඕන ප්‍රශ්නයක් අහන්න — බලන්න, request කරන්න, save කරන්න "
    "හැටි ඔක්කොම මම දන්නවා 😊\n\n"
    "{site} • {channel}"
)


# Said once, only when someone adds her to a chat she is not allowed to work in.
# Deliberately short: one line, no pitch, no arguing.
_WRONG_GROUP = (
    "අනේ මෙතන මට වැඩ කරන්න බෑ 😢\n\n"
    "මම {community} එකේ ප්‍රධාන group එකේ විතරයි ඉන්නේ. "
    "මාව එතනට එවන්න — එතන මම හැමෝටම උදව් කරනවා 🌸\n\n"
    "{site}"
)


def _fill(template: str, *, mention: str, chat: str, bot_mention: str) -> str:
    return template.format(
        mention=mention,
        chat=chat,
        bot_mention=bot_mention,
        site=SITE_URL,
        channel=CHANNEL_URL,
        credit=CREDIT_LINE,
    )


# Placeholders an admin may use in a custom welcome (/setwelcome). Order
# matters for the help text only.
WELCOME_PLACEHOLDERS = (
    ("{mention}", "අලුත් මෙම්බර්ව tag කරන link එක (නැත්නම් මුලටම auto දානවා)"),
    ("{name}", "අලුත් මෙම්බර්ගේ නම"),
    ("{chat}", "group එකේ නම"),
    ("{bot_mention}", "මගේ username එක"),
    ("{site}", "AniLanka site link එක"),
    ("{channel}", "Telegram channel link එක"),
    ("{credit}", "made with 💕 by AniLanka Community"),
)


def custom_welcome_text(
    template: str,
    *,
    mention: str,
    name: str,
    chat_title: str,
    bot_username: str,
) -> str:
    """
    Fill an admin-written welcome template.

    The template is plain text: HTML special characters are escaped first, so
    a member name or group title can never break the markup. Only our own
    placeholders are inserted as HTML afterwards. Unknown {tokens} are left
    alone, and a missing {mention} is prepended so the new member is always
    tagged. `mention` is pre-built HTML, `chat_title` is already escaped.
    """
    text = (template or "").strip()
    if "{mention}" not in text:
        text = "{mention}\n\n" + text
    safe = html.escape(text, quote=False)
    values = {
        "{mention}": mention,
        "{name}": html.escape(name or "මිතුරා", quote=False),
        "{chat}": chat_title,
        "{bot_mention}": f"@{bot_username}" if bot_username else "නෙතුකි",
        "{site}": SITE_URL,
        "{channel}": CHANNEL_URL,
        "{credit}": CREDIT_LINE,
    }
    for token, value in values.items():
        safe = safe.replace(token, value)
    return safe


def welcome_text(
    *,
    mention: str,
    chat_title: str,
    bot_username: str,
    custom: str = "",
    name: str = "",
) -> str:
    """
    A cute Sinhala welcome. `mention` must already be HTML-escaped.

    When the admins have saved a custom template it wins; otherwise one of
    the built-in greetings is picked at random.
    """
    if custom:
        return custom_welcome_text(
            custom,
            mention=mention,
            name=name,
            chat_title=chat_title,
            bot_username=bot_username,
        )
    template = random.choice(_WELCOMES)
    return _fill(
        template,
        mention=mention,
        chat=chat_title,
        bot_mention=f"@{bot_username}" if bot_username else "නෙතුකි",
    )


def bot_added_text(*, bot_username: str) -> str:
    return _fill(
        _BOT_ADDED,
        mention="",
        chat="",
        bot_mention=f"@{bot_username}" if bot_username else "නෙතුකි",
    )


def wrong_group_text() -> str:
    """One polite line for a chat outside ALLOWED_CHAT_IDS."""
    return _WRONG_GROUP.format(community=COMMUNITY, site=SITE_URL)


def about_text() -> str:
    """Plain-text blurb used by /start and /site."""
    return (
        f"{SITE_NAME} — {SITE_URL}\n"
        f"Channel: {CHANNEL_URL}\n"
        f"Request an anime: {SITE_URL}/request\n"
        f"My List: {SITE_URL}/my-list\n\n"
        f"{CREDIT_LINE}"
    )
