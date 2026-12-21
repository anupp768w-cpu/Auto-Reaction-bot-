"""
Coloured buttons (Telegram Bot API "style" field)
-------------------------------------------------
Telegram buttons ko 3 colours de sakta hai:
    "success" = green   (confirm / positive action)
    "primary" = blue    (main feature / navigation)
    "danger"  = red     (remove / cancel / ban)
Style na ho to button normal grey rehta hai (Back buttons ke liye).

IKB()  -> InlineKeyboardButton jo text dekh kar apne aap colour choose karta hai
KB()   -> KeyboardButton (reply keyboard) ke liye same
Kisi button ko manually colour dena ho to style="success"/"primary"/"danger"
(ya style=None grey ke liye) pass karein.

Purane Telegram apps par colour nahi dikhta, button normal grey dikhta hai —
koi error nahi aata.
"""

from aiogram.types import InlineKeyboardButton, KeyboardButton

_DANGER = ("❌", "🗑", "🚫", "⛔")
_SUCCESS = ("✅", "➕", "📦", "💳", "🚀", "💰", "💸")
_PRIMARY = (
    "📢", "👥", "⏰", "🗓", "🤖", "🔄", "🔍", "📋", "📥", "🌐", "🔧", "✏️",
    "📊", "🔢", "↩️", "😀", "📝", "🔗", "⚙️", "⬆️", "♾️", "💬", "💼", "🛠", "ℹ️", "🛡",
)
_PLAIN = ("🔙",)


def auto_style(text: str) -> str | None:
    t = (text or "").strip()
    if not t or t.startswith(_PLAIN):
        return None
    if t.startswith(_DANGER):
        return "danger"
    if t.startswith(_SUCCESS):
        return "success"
    if t.startswith(_PRIMARY):
        return "primary"
    return None


def IKB(text: str, **kwargs) -> InlineKeyboardButton:
    if "style" not in kwargs:
        style = auto_style(text)
        if style:
            kwargs["style"] = style
    elif kwargs["style"] is None:
        kwargs.pop("style")
    return InlineKeyboardButton(text=text, **kwargs)


def KB(text: str, **kwargs) -> KeyboardButton:
    if "style" not in kwargs:
        style = auto_style(text)
        if style:
            kwargs["style"] = style
    elif kwargs["style"] is None:
        kwargs.pop("style")
    return KeyboardButton(text=text, **kwargs)
