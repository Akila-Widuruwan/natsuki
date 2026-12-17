"""
Custom welcome messages captured from a real Telegram message.

An admin replies to any message with /setwelcome. That message becomes the
welcome: its text or caption with all formatting (bold, links, ...), its
GIF / photo / video, and its URL buttons. Placeholders like {mention} and
{name} are filled in for each new member, and the welcome is sent with the
same media and buttons.

Stored as a small JSON spec in the settings table of the memory DB.
"""

from __future__ import annotations

import html
import json

import anilanka as site_info

# Settings keys in the memory DB.
KEY = "welcome_spec"          # JSON spec (this module)
LEGACY_KEY = "welcome_template"  # plain text saved by /setwelcome <text>

KINDS = ("text", "photo", "animation", "video")
MAX_TEXT = 4000     # Telegram allows 4096; leaves room for the mention link
MAX_CAPTION = 1000  # Telegram allows 1024 for media captions

# Placeholders an admin may use in a welcome. Order is only for the help text.
PLACEHOLDERS = (
    ("{mention}", "අලුත් මෙම්බර්ව tag කරන link එක (නැත්නම් මුලටම auto දානවා)"),
    ("{name}", "අලුත් මෙම්බර්ගේ නම"),
    ("{chat}", "group එකේ නම"),
    ("{bot_mention}", "මගේ username එක"),
    ("{site}", "AniLanka site link එක"),
    ("{channel}", "Telegram channel link එක"),
    ("{credit}", "made with 💕 by AniLanka Community"),
)

_MEDIA_NAMES = {"photo": "photo", "animation": "GIF", "video": "video"}


# --------------------------------------------------------------------------
# Capturing a replied-to message
# --------------------------------------------------------------------------
def _buttons_from(markup) -> list[list[list[str]]]:
    """Keep the URL buttons of an inline keyboard, drop everything else."""
    rows = getattr(markup, "inline_keyboard", None) or []
    out: list[list[list[str]]] = []
    for row in rows:
        kept: list[list[str]] = []
        for button in row:
            url = getattr(button, "url", None)
            if not url:
                continue
            kept.append([str(getattr(button, "text", "") or "🔗"), str(url)])
        if kept:
            out.append(kept)
    return out


def _html_text(msg, attr_html: str, attr_plain: str) -> str:
    """HTML version of the message text/caption (PTB converts the entities)."""
    rich = getattr(msg, attr_html, None)
    if isinstance(rich, str):
        return rich
    plain = getattr(msg, attr_plain, None) or ""
    return html.escape(plain, quote=False)


def parse_message(msg) -> tuple[dict | None, str]:
    """
    Turn a replied-to message into a welcome spec.

    Returns (spec, "") on success, or (None, error_text) when the message is
    not something a welcome can be made of.
    """
    kind = ""
    file_id = ""
    if getattr(msg, "animation", None):
        kind, file_id = "animation", msg.animation.file_id
    elif getattr(msg, "photo", None):
        kind, file_id = "photo", msg.photo[-1].file_id
    elif getattr(msg, "video", None):
        kind, file_id = "video", msg.video.file_id
    elif getattr(msg, "text", None) is not None:
        kind = "text"
    else:
        return None, (
            "මේ message එක welcome එකක් විදිහට ගන්න බැහැ 😢\n"
            "text, GIF, photo නැත්නම් video එකකට reply කරලා /setwelcome එවන්න."
        )

    if kind == "text":
        template = _html_text(msg, "text_html", "text")
        limit = MAX_TEXT
    else:
        template = _html_text(msg, "caption_html", "caption")
        limit = MAX_CAPTION

    if len(template) > limit:
        return None, (
            f"අනේ මේක ටිකක් දිග වැඩියි ({len(template)} characters). "
            f"{limit} characters ට අඩුවෙන් එවන්න 🌸"
        )

    spec = {
        "kind": kind,
        "file_id": file_id,
        "text": template,
        "buttons": _buttons_from(getattr(msg, "reply_markup", None)),
    }
    return spec, ""


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------
def dumps(spec: dict) -> str:
    return json.dumps(spec, ensure_ascii=False)


def loads(raw: str) -> dict | None:
    """Read a stored spec back. None when missing, broken or incomplete."""
    try:
        spec = json.loads(raw or "")
    except (TypeError, ValueError):
        return None
    if not isinstance(spec, dict):
        return None
    kind = spec.get("kind")
    if kind not in KINDS:
        return None
    file_id = str(spec.get("file_id") or "")
    if kind != "text" and not file_id:
        return None
    buttons: list[list[list[str]]] = []
    for row in spec.get("buttons") or []:
        if not isinstance(row, list):
            continue
        kept = [
            [str(b[0]), str(b[1])]
            for b in row
            if isinstance(b, (list, tuple)) and len(b) >= 2
        ]
        if kept:
            buttons.append(kept)
    return {
        "kind": kind,
        "file_id": file_id,
        "text": str(spec.get("text") or ""),
        "buttons": buttons,
    }


def legacy_spec(plain: str) -> dict:
    """Wrap old plain-text templates (v1.23) as an escaped text spec."""
    return {
        "kind": "text",
        "file_id": "",
        "text": html.escape((plain or "").strip(), quote=False),
        "buttons": [],
    }


# --------------------------------------------------------------------------
# Rendering for one member
# --------------------------------------------------------------------------
def _tokens(name: str, chat_title: str, bot_username: str) -> dict[str, str]:
    return {
        "{name}": name,
        "{chat}": chat_title,
        "{bot_mention}": f"@{bot_username}" if bot_username else "නෙතුකි",
        "{site}": site_info.SITE_URL,
        "{channel}": site_info.CHANNEL_URL,
        "{credit}": site_info.CREDIT_LINE,
    }


def fill_html(template_html: str, *, mention: str, name: str, chat_title: str,
              bot_username: str) -> str:
    """
    Fill placeholders in an HTML template (already escaped/formatted).

    {mention} is inserted as real HTML; {name} and {chat} are escaped so a
    member name or group title can never break the markup. A missing
    {mention} is prepended so the new member is always tagged.
    """
    text = template_html or ""
    if "{mention}" not in text:
        # Empty caption (e.g. a photo with no text): just tag the member.
        text = "{mention}\n\n" + text if text.strip() else "{mention}"
    values = _tokens(name, chat_title, bot_username)
    values["{name}"] = html.escape(name or "මිතුරා", quote=False)
    values["{chat}"] = html.escape(chat_title or "අපේ group", quote=False)
    values["{mention}"] = mention
    for token, value in values.items():
        text = text.replace(token, value)
    return text


def fill_buttons(buttons, *, name: str, chat_title: str,
                 bot_username: str) -> list[list[tuple[str, str]]]:
    """Fill placeholders in button labels and URLs; returns (label, url) rows."""
    values = _tokens(name, chat_title, bot_username)
    values["{mention}"] = name or "AniLanka"
    rows: list[list[tuple[str, str]]] = []
    for row in buttons or []:
        out: list[tuple[str, str]] = []
        for label, url in row:
            for token, value in values.items():
                label = label.replace(token, value)
                url = url.replace(token, value)
            out.append((label, url))
        if out:
            rows.append(out)
    return rows


def render(spec: dict, *, user_id: int, first_name: str, chat_title: str,
           bot_username: str) -> dict:
    """Fill a spec for one new member: {kind, file_id, text, buttons}."""
    raw_name = (first_name or "").strip()
    shown = html.escape(raw_name or "හොඳ මිතුරා", quote=False)
    mention = f'<a href="tg://user?id={user_id}">{shown}</a>'
    return {
        "kind": spec.get("kind") or "text",
        "file_id": spec.get("file_id") or "",
        "text": fill_html(
            spec.get("text") or "",
            mention=mention,
            name=raw_name,
            chat_title=chat_title,
            bot_username=bot_username,
        ),
        "buttons": fill_buttons(
            spec.get("buttons") or [],
            name=raw_name,
            chat_title=chat_title,
            bot_username=bot_username,
        ),
    }
