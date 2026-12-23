"""
Main Bot (Manager)
-------------------
Reply keyboard:
  ➕ Add Worker Bot | 📋 My Bots
  💰 Refer & Earn
  🛠️ Support        | ℹ️ How It Works
  🛡️ Admin Panel     (visible to admins only)

Every user can add their own worker bot (➕ Add Worker Bot) and customize it
from 📋 My Bots — welcome message, reactions, force-join, restart, remove.

💰 Refer & Earn
  Every user gets a personal referral link. When a friend joins through it and
  becomes active (adds a worker bot — configurable), the referrer earns a reward
  in a wallet. From this menu a user can:
    📤 Share Link     — share the referral link
    💸 Withdraw       — request a UPI payout once the minimum balance is reached
    📜 My Withdrawals — see the status of past requests
  Admins approve payouts with one tap (✅ Paid / ❌ Reject & Refund).

/admin — Advanced Admin Panel (ADMIN_USER_ID / ADMIN_USER_IDS only):
  📊 Statistics           — users, bots, running workers, maintenance
  📢 Broadcast Now        — message every user instantly (optional coloured link buttons)
  ⏰ Schedule Broadcast    — send a message at a future date/time (optional coloured buttons)
  🗓️ Scheduled Broadcasts  — review / cancel pending schedules
  🤖 Manage Worker Bots    — manage ANY worker bot in the system
  🔄 Restart All Workers   — restart every active worker
  🔍 Find User             — user details + ban/unban
  📋 Banned Users          — banned list with one-tap unban
  💰 Refer & Earn          — reward amount, minimum withdrawal, ON/OFF, pending payouts
  📥 Export Users          — download all users as .csv
  🌐 Main Bot Force Join   — channels required before /start
  🔧 Maintenance Mode      — switch the whole bot off/on
  ✏️ Support Username      — update the support contact
"""

import asyncio
import csv
import html
import io
import json
import logging
import time
import os
import re
from contextlib import AsyncExitStack
from urllib.parse import quote
from datetime import datetime, timedelta, timezone

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message,
    CallbackQuery,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    BufferedInputFile,
    CopyTextButton,
)
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import (
    TelegramUnauthorizedError,
    TelegramAPIError,
    TelegramForbiddenError,
    TelegramBadRequest,
    TelegramRetryAfter,
)
from aiogram.utils.token import TokenValidationError

import db
import access
import premium_admin
import supporters
import worker_manager
from ui import IKB, KB, auto_style
from config import (
    BOT_NAME,
    MAIN_BOT_TOKEN,
    NEW_BOT_TOKEN,
    DEFAULT_REACTIONS,
    ADMIN_USER_ID,
    ADMIN_USER_IDS,
    DEFAULT_SUPPORT_USERNAME,
    DEFAULT_MAINTENANCE_MESSAGE,
    BROADCAST_DELAY_SECONDS,
    SCHEDULE_CHECK_INTERVAL_SECONDS,
    REFERRAL_QUALIFY_EVENT,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("main_bot")

dp = Dispatcher(storage=MemoryStorage())

# Set during startup; migration notices are sent only by the legacy bot.
OLD_BOT_ID: int | None = None


# ---------- Admin ID set (robust: works whether config has int/str/None) ----------

def _build_admin_ids() -> set[int]:
    ids = set()
    for raw in [ADMIN_USER_ID, *ADMIN_USER_IDS]:
        if raw is None:
            continue
        try:
            ids.add(int(raw))
        except (TypeError, ValueError):
            logger.warning(f"config.py me invalid admin id mila, ignore kar rahe hain: {raw!r}")
    return ids


ADMIN_IDS = _build_admin_ids()
access.ADMINS.update(ADMIN_IDS)


def _admin_check(user_id: int) -> bool:
    # Fail closed: unset admin IDs must never expose privileged controls.
    return bool(ADMIN_IDS) and user_id in ADMIN_IDS


# ---------- Guards (banned users + maintenance mode) ----------

import time as _time

_ban_cache: dict[int, tuple[float, bool]] = {}
_setting_cache: dict[str, tuple[float, str]] = {}
_GUARD_TTL = 20.0


async def _cached_is_banned(user_id: int) -> bool:
    now = _time.monotonic()
    hit = _ban_cache.get(user_id)
    if hit and now - hit[0] < _GUARD_TTL:
        return hit[1]
    val = await db.is_banned(user_id)
    if len(_ban_cache) > 50000:
        _ban_cache.clear()
    _ban_cache[user_id] = (now, val)
    return val


async def _cached_setting(key: str, default: str):
    now = _time.monotonic()
    hit = _setting_cache.get(key)
    if hit and now - hit[0] < _GUARD_TTL:
        return hit[1]
    val = await db.get_setting(key, default)
    _setting_cache[key] = (now, val)
    return val


@dp.message.outer_middleware()
async def ban_guard_middleware(handler, event: Message, data):
    user = event.from_user
    if user and user.id not in ADMIN_IDS and await _cached_is_banned(user.id):
        await event.answer("⛔ <b>Access Restricted</b>\n\nYour access to this bot has been suspended. If you believe this is a mistake, please contact support.")
        return
    return await handler(event, data)


@dp.message.outer_middleware()
async def maintenance_guard_middleware(handler, event: Message, data):
    user = event.from_user
    if user and user.id not in ADMIN_IDS:
        mode = await _cached_setting("maintenance_mode", "off")
        if mode == "on":
            msg = await db.get_setting("maintenance_message", DEFAULT_MAINTENANCE_MESSAGE)
            await event.answer(msg)
            return
    return await handler(event, data)


# ---------- Reply Keyboard ----------

BTN_ADD_BOT = "➕ Add Worker Bot"
BTN_MY_BOTS = "📋 My Bots"
BTN_SUPPORT = "🛠️ Support"
BTN_REFER = "💰 Refer & Earn"
BTN_GUIDE = "ℹ️ How It Works"
BTN_ADMIN = "🛡️ Admin Panel"
BTN_CANCEL = "❌ Cancel"


MENU_DEFAULTS = [
    {"action": "add", "emoji": "➕", "label": "Add Worker Bot", "row": 1, "visible": True},
    {"action": "mybots", "emoji": "📋", "label": "My Bots", "row": 1, "visible": True},
    {"action": "refer", "emoji": "💰", "label": "Refer & Earn", "row": 2, "visible": True},
    {"action": "support", "emoji": "🛠️", "label": "Support", "row": 3, "visible": True},
    {"action": "guide", "emoji": "ℹ️", "label": "How It Works", "row": 3, "visible": True},
    {"action": "admin", "emoji": "🛡️", "label": "Admin Panel", "row": 4, "visible": True},
]
MENU_ACTIONS = {item["action"] for item in MENU_DEFAULTS}

async def _get_menu_config():
    raw = await db.get_setting("main_menu_config", "")
    if raw:
        try:
            items = json.loads(raw)
            if isinstance(items, list) and {x.get("action") for x in items if isinstance(x, dict)} == MENU_ACTIONS:
                return items
        except (ValueError, TypeError):
            logger.warning("Invalid main_menu_config; using defaults")
    return [dict(x) for x in MENU_DEFAULTS]

async def main_menu_kb(user_id: int | None = None) -> ReplyKeyboardMarkup:
    items = await _get_menu_config()
    rows_by_number = {}
    for item in items:
        action = item.get("action")
        if not item.get("visible", True):
            continue
        if action == "admin" and (user_id is None or not _admin_check(user_id)):
            continue
        label = str(item.get("label") or "").strip()[:50]
        emoji = str(item.get("emoji") or "").strip()[:16]
        if not label:
            continue
        text = f"{emoji} {label}".strip()
        row = max(1, min(8, int(item.get("row", 1))))
        rows_by_number.setdefault(row, []).append(KB(text=text))
    rows = [rows_by_number[k] for k in sorted(rows_by_number) if rows_by_number[k]]
    return ReplyKeyboardMarkup(keyboard=rows or [[KB(text=BTN_ADD_BOT)]], resize_keyboard=True)


def cancel_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KB(text=BTN_CANCEL)]],
        resize_keyboard=True,
    )


# ---------- FSM States ----------

class AddBotFlow(StatesGroup):
    waiting_token = State()


class MyBotsFlow(StatesGroup):
    choosing_bot = State()
    menu = State()
    waiting_welcome_text = State()
    waiting_force_join_channel = State()
    waiting_reactions = State()
    waiting_chat_reactions = State()


class AdminPanelFlow(StatesGroup):
    choosing_bot = State()
    menu = State()
    waiting_welcome_text = State()
    waiting_force_join_channel = State()
    waiting_reactions = State()
    waiting_support_username = State()
    waiting_ban_id = State()
    waiting_unban_id = State()
    waiting_user_lookup = State()
    waiting_worker_count = State()
    waiting_main_fj_channel = State()
    waiting_ref_reward = State()
    waiting_ref_min = State()
    waiting_content_text = State()
    waiting_content_page = State()
    waiting_content_buttons = State()
    waiting_menu_config = State()
    waiting_migration_link = State()
    waiting_migration_message = State()


class ReferFlow(StatesGroup):
    waiting_upi = State()


class BroadcastFlow(StatesGroup):
    waiting_content = State()
    waiting_buttons = State()
    waiting_confirm = State()


class ScheduleBroadcastFlow(StatesGroup):
    waiting_content = State()
    waiting_buttons = State()
    waiting_datetime = State()
    waiting_confirm = State()


# ---------- Main-bot Force Join helpers ----------

JOINED_STATUSES = {"member", "administrator", "creator"}
ADMIN_STATUSES = {"administrator", "creator"}


def _normalize_channel_input(text: str) -> str:
    """User agar @username, plain username, ya https://t.me/xxx link -
    kuch bhi paste kare, sabko ek jaisa '@username' format me badal deta
    hai. Isse force-join channel add karte waqt galat format save hone
    (aur isliye check hamesha fail hone) ki dikkat nahi hoti."""
    text = text.strip()
    text = re.sub(r"^(https?://)?(t\.me|telegram\.me)/", "", text, flags=re.IGNORECASE)
    text = text.strip().lstrip("@").strip().rstrip("/")
    return "@" + text if text else text


async def _channel_admin_problem(bot: Bot, channel: str) -> str | None:
    """Channel ko force-join list me add karte hi ye check karta hai ki
    diya gaya bot us channel me ADMIN hai ya nahi (get_chat_member se
    verify hota hai) — kyunki isi ek cheez ki wajah se force-join check
    silently fail hota hai. Agar sab theek hai to None return hota hai,
    warna user ko dikhane laayak clear reason string milti hai."""
    try:
        me = await bot.get_me()
    except TelegramAPIError as e:
        return f"The bot token appears to be invalid or expired ({e.__class__.__name__})."

    try:
        member = await bot.get_chat_member(chat_id=channel, user_id=me.id)
    except TelegramAPIError as e:
        return (
            f"The bot could not access <b>{channel}</b> ({e.__class__.__name__}). "
            "Please confirm that (1) the username is correct (public channel) and "
            f"(2) the bot (@{me.username}) has already been added to that channel."
        )
    if member.status not in ADMIN_STATUSES:
        return (
            f"The bot is only a <b>{member.status}</b> in <b>{channel}</b>, not an "
            "<b>admin</b>. It must be an admin there to verify members, otherwise "
            "users will never pass the join check."
        )
    return None


async def _worker_channel_admin_problem(token: str, channel: str) -> str | None:
    """Worker-bot force-join channels ke liye same admin-check, sirf yahan
    check karne wala bot MAIN bot nahi balki us specific worker bot ka
    token hota hai. Agar worker abhi live chal raha hai to wahi running
    Bot instance reuse karta hai (extra session nahi kholta), warna ek
    temporary Bot bana kar check karta hai."""
    if not token:
        return "The bot token could not be found. Please reopen the bot from 'My Bots' and try again."
    info = worker_manager.running_workers.get(token)
    running_bot = info.get("bot") if info else None
    temp_bot = None
    bot = running_bot
    if bot is None:
        try:
            temp_bot = Bot(token=token, default=DefaultBotProperties(parse_mode="HTML"))
            bot = temp_bot
        except Exception as e:
            return f"The bot token appears to be invalid ({e})."
    try:
        return await _channel_admin_problem(bot, channel)
    finally:
        if temp_bot:
            await temp_bot.session.close()


async def _is_user_joined(bot: Bot, channel: str, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id=channel, user_id=user_id)
        return member.status in JOINED_STATUSES
    except TelegramAPIError as e:
        logger.warning(f"Main-bot force-join check failed for {channel}: {e}")
        return False


async def _main_pending_channels(bot: Bot, user_id: int) -> list[str]:
    channels = await db.list_main_force_join_channels()
    pending = []
    for ch in channels:
        if not await _is_user_joined(bot, ch, user_id):
            pending.append(ch)
    return pending


def _main_force_join_kb(channels: list[str]) -> InlineKeyboardMarkup:
    rows = []
    for ch in channels:
        clean = ch.lstrip("@")
        rows.append([IKB(text=f"📢 Join {ch}", url=f"https://t.me/{clean}")])
    rows.append([IKB(text="✅ I've Joined — Continue", callback_data="mainfj:check")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _send_main_welcome(message: Message):
    default_text = (
        f"👋 <b>Welcome to {BOT_NAME}</b>\\n\\n"
        "🤖 Run your own <b>automatic reaction bots</b> in minutes. Add any "
        "Telegram bot token and it will instantly start reacting "
        "(👍 🔥 ❤️ and more) to every new post in your channel or group.\\n\\n"
        "⚡ <b>Fast Setup</b>  •  🎯 <b>Reliable</b>  •  🔒 <b>Data Safe</b>\\n"
        "━━━━━━━━━━━━━━━━━━━━━\\n"
        f"👉 <b>{BTN_ADD_BOT}</b> — activate a new worker bot\\n"
        f"👉 <b>{BTN_MY_BOTS}</b> — customize your bots\\n"
        f"👉 <b>{BTN_REFER}</b> — invite friends and earn\\n\\n"
        "<b>Important:</b> make your worker bot an <u>admin</u> in your "
        "channel or group, otherwise reactions cannot be applied."
    )
    custom_text = await db.get_setting("main_welcome_message", "")
    rows = []
    raw_buttons = await db.get_setting("main_welcome_url_buttons", "")
    for line in (raw_buttons or "").splitlines():
        try:
            label, url = [part.strip() for part in line.split("|", 1)]
            if label and (url.startswith("https://") or url.startswith("http://")):
                rows.append([IKB(text=label[:64], url=url)])
        except ValueError:
            continue
    inline_markup = InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
    await message.answer(custom_text or default_text,
                         reply_markup=await main_menu_kb(message.from_user.id))
    if inline_markup:
        await message.answer("✨ Quick links", reply_markup=inline_markup)


# ---------- New-user notification (admins) ----------

_bg_tasks: set = set()


def _spawn(coro):
    """Fire-and-forget task (reference rakhta hai taaki GC na kar de)."""
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    return task


def _new_user_text(user, referrer_id: int | None = None) -> str:
    name = html.escape(user.full_name or user.first_name or "User")
    uname = f" (@{html.escape(user.username)})" if user.username else ""
    return (
        "🐣 <b>New user joined !!</b>\n"
        f'<a href="tg://user?id={user.id}">{name}</a>{uname}\n'
        f"ID: <code>{user.id}</code>"
        + (f"\n🔗 Invited by: <code>{referrer_id}</code>" if referrer_id else "")
    )


async def _notify_admins_new_user(bot: Bot, user, referrer_id: int | None = None):
    text = _new_user_text(user, referrer_id)
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, text)
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            try:
                await bot.send_message(admin_id, text)
            except TelegramAPIError:
                pass
        except TelegramAPIError as e:
            # Admin ne bot start nahi kiya / block kar diya — ignore.
            logger.warning(f"New-user notification admin {admin_id} ko nahi gaya: {e}")


# ---------- Basic commands ----------

access.register(dp, main=True)


@dp.message(Command("start"), flags={"premium_public": True})
async def cmd_start(message: Message, state: FSMContext, command: CommandObject):
    await state.clear()

    try:
        if await db.is_banned(message.from_user.id):
            await message.answer("⛔ Your access to this bot has been suspended.")
            return

        # Referral link: /start ref_<referrer_id>. Referrer asli user hona
        # chahiye aur khud ko refer nahi kar sakte. Referral sirf BRAND-NEW
        # user par lagta hai (add_user purane user par referred_by nahi likhta).
        referrer_id = None
        payload = (command.args or "").strip()
        if payload.startswith("ref_") and payload[4:].isdigit():
            candidate = int(payload[4:])
            if candidate != message.from_user.id and await db.get_user(candidate):
                referrer_id = candidate

        is_new_user = await db.add_user(
            user_id=message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
            referred_by=referrer_id,
        )

        # Naya user pehli baar main bot /start kare to admins ko batao
        # (admin khud naya ho to usse notify nahi karte).
        if is_new_user and message.from_user.id not in ADMIN_IDS:
            _spawn(
                _notify_admins_new_user(
                    message.bot, message.from_user, referrer_id if is_new_user else None
                )
            )

        if not await access.active(message.from_user.id):
            return await access.prompt(message, main=True)

        # Optional old-to-new bot migration notice. This runs in the SAME
        # reaction-bot process; reaction workers and all existing features stay active.
        if message.from_user.id not in ADMIN_IDS and message.bot.id == OLD_BOT_ID:
            migration_enabled = (await db.get_setting("migration_enabled", "0")) == "1"
            migration_link = (await db.get_setting("migration_new_bot_link", "")).strip()
            if migration_enabled and migration_link:
                migration_text = await db.get_setting(
                    "migration_message",
                    "🚀 <b>We've upgraded our Auto Reaction Bot!</b>\n\n"
                    "Move to our new, optimized version for faster reactions,\n"
                    "per-channel settings, Smart Reactions, custom emoji support,\n"
                    "edited-post reactions, analytics and advanced controls.\n\n"
                    "Tap below to open the new bot.",
                )
                try:
                    await message.answer(
                        migration_text,
                        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                            InlineKeyboardButton(text="🚀 Open New Bot", url=migration_link)
                        ]]),
                    )
                    return
                except TelegramAPIError as migration_error:
                    logger.warning("Migration notice send failed: %s", migration_error)

        # Force-join check — admins is check se hamesha exempt hain.
        if message.from_user.id not in ADMIN_IDS:
            pending = await _main_pending_channels(message.bot, message.from_user.id)
            if pending:
                await message.answer(
                    "🔒 <b>One Last Step</b>\n\n"
                    "Please join the channels below to unlock the bot. Once "
                    "you're done, tap <b>I've Joined</b> to continue:",
                    reply_markup=_main_force_join_kb(pending),
                )
                return

        if _QUALIFY_ON_START:
            _spawn(_try_credit_referral(message.bot, message.from_user.id))

        await _send_main_welcome(message)
    except Exception as e:
        logger.exception(f"/start crash hua user={message.from_user.id}: {e}")
        await message.answer(
            "⚠️ Something went wrong on our side. Please try again in a "
            "moment, or contact support if the issue persists."
        )


@dp.message(Command("myid"))
async def cmd_myid(message: Message):
    """Har user apni numeric Telegram ID yahan se le sakta hai — isse hi
    ADMIN_USER_ID config.py me set karna hota hai."""
    await message.answer(
        f"🆔 Your Telegram User ID: <code>{message.from_user.id}</code>\n\n"
        "To grant yourself admin access, set this number as "
        "<code>ADMIN_USER_ID</code> in <code>config.py</code> (without quotes)."
    )


@dp.callback_query(F.data == "mainfj:check")
async def on_mainfj_check(callback: CallbackQuery):
    pending = await _main_pending_channels(callback.bot, callback.from_user.id)
    if pending:
        await callback.answer("❌ You haven't joined all the required channels yet.", show_alert=True)
        return
    await callback.answer("✅ Verified successfully!")
    await callback.message.delete()
    if _QUALIFY_ON_START:
        _spawn(_try_credit_referral(callback.bot, callback.from_user.id))
    await _send_main_welcome(callback.message)


@dp.message(Command("about"))
async def on_about(message: Message):
    custom = await db.get_setting("about_page_message", "")
    text = custom.replace("{bot_name}", BOT_NAME) if custom else (
        f"✨ <b>About {BOT_NAME}</b>\n\nA Telegram automation platform for managing worker bots and automatic reactions.")
    await message.answer(text, parse_mode="HTML", reply_markup=await main_menu_kb(message.from_user.id))


@dp.message(F.text == BTN_SUPPORT)
async def on_support(message: Message):
    support_username = await db.get_setting("support_username", DEFAULT_SUPPORT_USERNAME)
    custom = await db.get_setting("support_page_message", "")
    text = custom.replace("{support}", support_username) if custom else (
        f"🛠️ <b>Support</b>\n\nQuestions, issues or feedback? Reach our team directly at "
        f"<b>{support_username}</b>\n\nWe reply as quickly as we can. Thank you for your patience 🙏")
    await message.answer(text, parse_mode="HTML", reply_markup=await main_menu_kb(message.from_user.id))


@dp.message(F.text == BTN_GUIDE)
async def on_guide(message: Message):
    support_username = await db.get_setting("support_username", DEFAULT_SUPPORT_USERNAME)
    custom = await db.get_setting("guide_page_message", "")
    if custom:
        await message.answer(custom.replace("{support}", support_username), parse_mode="HTML",
                             reply_markup=await main_menu_kb(message.from_user.id))
        return
    await message.answer(
        "ℹ️ <b>How It Works</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"<b>1️⃣ {BTN_ADD_BOT}</b>\n"
        "   Send the token of your worker bot (create one with\n"
        "   @BotFather → /newbot).\n\n"
        "<b>2️⃣ Add the bot to your channel or group</b>\n"
        "   Open your worker bot and send /start — you'll find "
        "'Add to Channel' and 'Add to Group' buttons. Make sure the bot is "
        "an <u>admin</u> there.\n\n"
        f"<b>3️⃣ {BTN_MY_BOTS}</b>\n"
        "   Customize the welcome message, reactions and force-join "
        "channels of each bot.\n\n"
        f"<b>4️⃣ {BTN_REFER}</b>\n"
        "   Share your personal link — earn money for every friend who joins and gets started.\n\n"
        "✨ That's it — every new post now receives automatic reactions. "
        f"Need help? Contact <b>{support_username}</b>.",
        reply_markup=await main_menu_kb(message.from_user.id),
    )


@dp.message(F.text == BTN_CANCEL)
async def on_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("✅ Action cancelled.", reply_markup=await main_menu_kb(message.from_user.id))


_TOKEN_RE = re.compile(r"\d{6,}:[A-Za-z0-9_-]{30,}")


def _extract_bot_token(text: str) -> str | None:
    """User agar sirf token bheje, poora BotFather message copy-paste kare,
    ya token ke beech me accidental space/newline aa jaaye — sab cases me
    se sahi token nikaalne ki koshish karta hai. Kuch valid na mile to
    None return karta hai."""
    if not text:
        return None
    match = _TOKEN_RE.search(text)
    if match:
        return match.group(0)
    cleaned = re.sub(r"\s+", "", text)
    return cleaned or None


# ---------- Add Bot flow ----------

@dp.message(F.text == BTN_ADD_BOT)
async def start_add_bot(message: Message, state: FSMContext):
    await state.set_state(AddBotFlow.waiting_token)
    await message.answer(
        "🔑 Please send your worker bot <b>token</b> (get it from "
        "@BotFather → /newbot):",
        reply_markup=cancel_kb(),
    )


@dp.message(AddBotFlow.waiting_token, ~F.text.startswith("/"))
async def receive_token(message: Message, state: FSMContext):
    token = _extract_bot_token(message.text)
    await state.clear()

    if not token:
        await message.answer(
            "❌ We couldn't recognise that token. Please paste only the bot token "
            "(for example <code>123456:ABC-DEF...</code>) with no extra text.",
            reply_markup=await main_menu_kb(message.from_user.id),
        )
        return

    try:
        temp_bot = Bot(token=token)
    except TokenValidationError:
        await message.answer(
            "❌ This token has an invalid format. Please copy the complete token "
            "from BotFather and paste only that.",
            reply_markup=await main_menu_kb(message.from_user.id),
        )
        return

    try:
        me = await temp_bot.get_me()
    except TelegramUnauthorizedError:
        await message.answer(
            "❌ This token is invalid. Please send a valid bot token.",
            reply_markup=await main_menu_kb(message.from_user.id),
        )
        return
    except TelegramAPIError as e:
        await message.answer(f"❌ Telegram error: {e}", reply_markup=await main_menu_kb(message.from_user.id))
        return
    finally:
        await temp_bot.session.close()

    existing = await db.get_bot(token)
    if existing and existing["owner_id"] != message.from_user.id:
        await message.answer(
            "❌ This bot token is already registered under another account.",
            reply_markup=await main_menu_kb(message.from_user.id),
        )
        return

    await db.add_bot(token=token, owner_id=message.from_user.id, bot_username=me.username)
    await worker_manager.start_worker(token, message.from_user.id)

    # Refer & Earn: referred user ne pehla worker bot add kiya => referral qualify.
    if not _QUALIFY_ON_START:
        _spawn(_try_credit_referral(message.bot, message.from_user.id))

    await message.answer(
        f"✅ <b>Worker bot @{me.username} is now live!</b> 🎉\n\n"
        f"👉 Open @{me.username} and send <b>/start</b> — you'll see the "
        "'Add to Channel' and 'Add to Group' buttons.\n\n"
        f"😀 Default reactions: {' '.join(DEFAULT_REACTIONS)}\n\n"
        f"⚙️ Use <b>{BTN_MY_BOTS}</b> to customize the welcome message, "
        "reactions or force-join channels.",
        reply_markup=await main_menu_kb(message.from_user.id),
    )


# ---------- My Bots (self-service, owner-only) ----------

def _bot_list_kb(rows, prefix: str, back_cb: str) -> InlineKeyboardMarkup:
    buttons = [
        [IKB(text=f"🤖 @{r['bot_username']}", callback_data=f"{prefix}:{i}")]
        for i, r in enumerate(rows)
    ]
    buttons.append([IKB(text="🔙 Back", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def _my_bot_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [IKB(text="📝 Welcome Message", callback_data="mb:welcome")],
            [IKB(text="🔗 Force Join Channels", callback_data="mb:forcejoin")],
            [IKB(text="😀 Reactions", callback_data="mb:reactions")],
            [IKB(text="🎛️ Channel & Group Settings", callback_data="mb:chats")],
            [IKB(text="🔄 Restart Bot", callback_data="mb:restart")],
            [IKB(text="🗑️ Remove Bot", callback_data="mb:removebot")],
            [IKB(text="🔙 Back to My Bots", callback_data="mb:list")],
        ]
    )


async def _my_force_join_menu_kb(token: str) -> InlineKeyboardMarkup:
    channels = await db.list_force_join_channels(token)
    rows = [
        [IKB(text=f"❌ {ch}", callback_data=f"mfj_del:{ch}")]
        for ch in channels
    ]
    rows.append([IKB(text="➕ Add Channel", callback_data="mfj_add")])
    rows.append([IKB(text="🔙 Back", callback_data="mb:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _owned_bot_or_none(token: str, user_id: int):
    row = await db.get_bot(token)
    if not row or row["owner_id"] != user_id:
        return None
    return row


@dp.message(F.text == BTN_MY_BOTS)
async def on_my_bots(message: Message, state: FSMContext):
    rows = await db.get_bots_by_owner(message.from_user.id)
    if not rows:
        await message.answer(
            "📋 <b>My Bots</b>\n\n"
            "You haven't added any worker bots yet.\n"
            f"👉 Tap <b>{BTN_ADD_BOT}</b> to add your first one.",
            reply_markup=await main_menu_kb(message.from_user.id),
        )
        return
    await state.set_state(MyBotsFlow.choosing_bot)
    await state.update_data(my_bot_tokens=[r["token"] for r in rows])
    await message.answer(
        "📋 <b>My Bots</b>\n\nWhich bot would you like to manage?",
        reply_markup=_bot_list_kb(rows, prefix="mb_pick", back_cb="mb:close"),
    )


@dp.callback_query(F.data == "mb:close")
async def on_mb_close(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.delete()
    await callback.answer()


@dp.callback_query(F.data == "mb:list")
async def on_mb_list(callback: CallbackQuery, state: FSMContext):
    rows = await db.get_bots_by_owner(callback.from_user.id)
    if not rows:
        await callback.message.edit_text("📋 You don't have any worker bots at the moment.")
        await callback.answer()
        return
    await state.set_state(MyBotsFlow.choosing_bot)
    await state.update_data(my_bot_tokens=[r["token"] for r in rows])
    await callback.message.edit_text(
        "📋 <b>My Bots</b>\n\nWhich bot would you like to manage?",
        reply_markup=_bot_list_kb(rows, prefix="mb_pick", back_cb="mb:close"),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("mb_pick:"))
async def on_mb_pick(callback: CallbackQuery, state: FSMContext):
    idx = int(callback.data.split(":")[1])
    data = await state.get_data()
    tokens = data.get("my_bot_tokens", [])
    if idx >= len(tokens):
        await callback.answer("Invalid selection.", show_alert=True)
        return
    token = tokens[idx]
    row = await _owned_bot_or_none(token, callback.from_user.id)
    if not row:
        await callback.answer("⛔ This bot does not belong to your account.", show_alert=True)
        return
    await state.update_data(my_current_token=token)
    await state.set_state(MyBotsFlow.menu)
    status = "🟢 Running" if worker_manager.is_live(token) else "🔴 Stopped"
    await callback.message.edit_text(
        f"⚙️ <b>@{row['bot_username']}</b> ({status})\n\nWhat would you like to do?",
        reply_markup=_my_bot_menu_kb(),
    )
    await callback.answer()


@dp.callback_query(F.data == "mb:menu")
async def on_mb_menu_back(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    token = data.get("my_current_token")
    row = await _owned_bot_or_none(token, callback.from_user.id)
    if not row:
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(MyBotsFlow.menu)
    status = "🟢 Running" if worker_manager.is_live(token) else "🔴 Stopped"
    await callback.message.edit_text(
        f"⚙️ <b>@{row['bot_username']}</b> ({status})\n\nWhat would you like to do?",
        reply_markup=_my_bot_menu_kb(),
    )
    await callback.answer()


@dp.callback_query(F.data == "mb:chats")
async def on_mb_chats(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    token = data.get("my_current_token")
    if not await _owned_bot_or_none(token, callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    chats = await db.list_worker_chats(token)
    if not chats:
        await callback.message.edit_text(
            "🎛️ <b>Channel & Group Settings</b>\n\n"
            "No chats detected yet. Add your worker bot as an admin/member to a channel or group and let it receive a new post/message. Then open this page again.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[IKB(text="🔙 Back", callback_data="mb:menu")]])
        )
        await callback.answer()
        return
    await state.update_data(my_chat_ids=[int(c["chat_id"]) for c in chats])
    rows = []
    for i, chat in enumerate(chats[:40]):
        title = (chat.get("chat_title") or str(chat["chat_id"]))[:35]
        kind = "📢" if chat.get("chat_type") == "channel" else "👥"
        rows.append([IKB(text=f"{kind} {title}", callback_data=f"mb:chat:{i}")])
    rows.append([IKB(text="🔙 Back", callback_data="mb:menu")])
    await callback.message.edit_text("🎛️ <b>Channel & Group Settings</b>\n\nSelect a chat to configure its reactions:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


@dp.callback_query(F.data.regexp(r"^mb:chat:\d+$"))
async def on_mb_chat_detail(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    token = data.get("my_current_token")
    if not await _owned_bot_or_none(token, callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    try:
        idx = int(callback.data.rsplit(":", 1)[1])
        chat_id = data.get("my_chat_ids", [])[idx]
    except (ValueError, IndexError, TypeError):
        await callback.answer("Chat list expired. Open it again.", show_alert=True)
        return
    cfg = await db.get_worker_chat_settings(token, chat_id)
    chats = await db.list_worker_chats(token)
    chat = next((x for x in chats if int(x["chat_id"]) == int(chat_id)), {})
    enabled = bool(cfg.get("enabled", True))
    smart = bool(cfg.get("smart_mode", False))
    reactions = cfg.get("reactions") or "(use bot-wide reactions)"
    await state.update_data(my_chat_id=int(chat_id), my_chat_index=idx)
    rows = [
        [IKB(text=f"{'🟢' if enabled else '🔴'} Reactions: {'ON' if enabled else 'OFF'}", callback_data=f"mb:chat:enabled:{idx}")],
        [IKB(text=f"🧠 Smart mode: {'ON' if smart else 'OFF'}", callback_data=f"mb:chat:smart:{idx}")],
        [IKB(text="😀 Set custom reactions", callback_data=f"mb:chat:reactions:{idx}")],
        [IKB(text="🔙 Chat list", callback_data="mb:chats")],
    ]
    await callback.message.edit_text(
        f"🎛️ <b>{chat.get('chat_title') or chat_id}</b>\n<code>{chat_id}</code>\n\n"
        f"Status: {'Enabled' if enabled else 'Paused'}\nSmart mode: {'Enabled' if smart else 'Disabled'}\nReactions: <code>{reactions}</code>\n\n"
        "Smart mode selects from your configured reactions based on message content. If no matching category is found, it uses your full configured list.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("mb:chat:enabled:"))
async def on_mb_chat_enabled(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data(); token = data.get("my_current_token")
    if not await _owned_bot_or_none(token, callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True); return
    idx = int(callback.data.rsplit(":", 1)[1]); chat_id = data.get("my_chat_ids", [])[idx]
    cfg = await db.get_worker_chat_settings(token, chat_id)
    await db.update_worker_chat_settings(token, chat_id, enabled=not bool(cfg.get("enabled", True)))
    callback.data = f"mb:chat:{idx}"
    await on_mb_chat_detail(callback, state)


@dp.callback_query(F.data.startswith("mb:chat:smart:"))
async def on_mb_chat_smart(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data(); token = data.get("my_current_token")
    if not await _owned_bot_or_none(token, callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True); return
    idx = int(callback.data.rsplit(":", 1)[1]); chat_id = data.get("my_chat_ids", [])[idx]
    cfg = await db.get_worker_chat_settings(token, chat_id)
    await db.update_worker_chat_settings(token, chat_id, smart_mode=not bool(cfg.get("smart_mode", False)))
    callback.data = f"mb:chat:{idx}"
    await on_mb_chat_detail(callback, state)


@dp.callback_query(F.data.startswith("mb:chat:reactions:"))
async def on_mb_chat_reactions(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data(); token = data.get("my_current_token")
    if not await _owned_bot_or_none(token, callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True); return
    idx = int(callback.data.rsplit(":", 1)[1]); chat_id = data.get("my_chat_ids", [])[idx]
    await state.update_data(my_chat_id=int(chat_id), my_chat_index=idx)
    await state.set_state(MyBotsFlow.waiting_chat_reactions)
    await callback.message.edit_text(
        "Send reactions separated by spaces. Standard examples: <code>👍 🔥 ❤️</code>\n\n"
        "For a Telegram Premium custom emoji, send its custom emoji ID as <code>ce:1234567890123456789</code>. "
        "You can mix standard emojis and custom IDs.\n\n"
        "Send <code>default</code> to use the bot-wide reaction list.\n"
        "Tip: custom IDs must be valid reaction emoji IDs supported in that chat."
    )
    await callback.answer()


@dp.message(MyBotsFlow.waiting_chat_reactions, ~F.text.startswith("/"))
async def mb_receive_chat_reactions(message: Message, state: FSMContext):
    data = await state.get_data(); token = data.get("my_current_token"); chat_id = data.get("my_chat_id")
    if not await _owned_bot_or_none(token, message.from_user.id):
        await state.clear(); return
    raw = message.text.strip()
    if raw.lower() == "default":
        await db.update_worker_chat_settings(token, int(chat_id), reactions=None)
    else:
        emojis = raw.split()
        valid = [x for x in emojis if (x.startswith("ce:") and x[3:].isdigit() and x[3:] != "0") or not x.startswith("ce:")]
        if not valid or len(valid) > 20 or len(valid) != len(emojis):
            await message.answer(
                "Please send 1–20 valid reactions. Use normal emojis or custom IDs in "
                "<code>ce:1234567890123456789</code> format."
            ); return
        await db.update_worker_chat_settings(token, int(chat_id), reactions=",".join(dict.fromkeys(valid)))
    await state.set_state(MyBotsFlow.menu)
    await message.answer("✅ Chat reactions updated.", reply_markup=await main_menu_kb(message.from_user.id))
    chats = await db.list_worker_chats(token)
    await state.update_data(my_chat_ids=[int(c["chat_id"]) for c in chats])
    idx = data.get("my_chat_index", 0)
    await message.answer("Open Channel & Group Settings to review the updated configuration.", reply_markup=_my_bot_menu_kb())


@dp.callback_query(F.data == "mb:welcome")
async def on_mb_welcome(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    token = data.get("my_current_token")
    if not await _owned_bot_or_none(token, callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(MyBotsFlow.waiting_welcome_text)
    await callback.message.edit_text(
        "📝 Send your new welcome message.\n\n"
        "Tip: write <code>{bot_name}</code> and it will be replaced with the "
        "bot's username automatically. HTML tags such as &lt;b&gt; and &lt;i&gt; "
        "are supported."
    )
    await callback.answer()


@dp.message(MyBotsFlow.waiting_welcome_text, ~F.text.startswith("/"))
async def mb_receive_welcome(message: Message, state: FSMContext):
    data = await state.get_data()
    token = data.get("my_current_token")
    row = await _owned_bot_or_none(token, message.from_user.id)
    if not row:
        await state.clear()
        return
    await db.set_welcome_message(token, row["owner_id"], message.text)
    await state.set_state(MyBotsFlow.menu)
    await message.answer("✅ Welcome message updated successfully!", reply_markup=await main_menu_kb(message.from_user.id))
    row = await db.get_bot(token)
    await message.answer(f"⚙️ <b>@{row['bot_username']}</b>", reply_markup=_my_bot_menu_kb())


@dp.callback_query(F.data == "mb:forcejoin")
async def on_mb_forcejoin(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    token = data.get("my_current_token")
    if not await _owned_bot_or_none(token, callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await callback.message.edit_text(
        "🔗 <b>Force Join Channels</b>\n\n"
        "Users must join these channels before they can use the bot.\n"
        "⚠️ The worker bot must be an <b>admin</b> in each channel, otherwise "
        "the check will fail.",
        reply_markup=await _my_force_join_menu_kb(token),
    )
    await callback.answer()


@dp.callback_query(F.data == "mfj_add")
async def on_mfj_add(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    token = data.get("my_current_token")
    if not await _owned_bot_or_none(token, callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(MyBotsFlow.waiting_force_join_channel)
    await callback.message.edit_text(
        "Send the channel <b>@username</b> (for example <code>@mychannel</code>):"
    )
    await callback.answer()


@dp.message(MyBotsFlow.waiting_force_join_channel, ~F.text.startswith("/"))
async def mfj_receive_channel(message: Message, state: FSMContext):
    data = await state.get_data()
    token = data.get("my_current_token")
    if not await _owned_bot_or_none(token, message.from_user.id):
        await state.clear()
        return
    channel = _normalize_channel_input(message.text)
    if not channel or channel == "@":
        await message.answer("❌ We couldn't recognise that channel username or link. Please try again.")
        return

    problem = await _worker_channel_admin_problem(token, channel)
    await db.add_force_join_channel(token, channel)
    await state.set_state(MyBotsFlow.menu)

    if problem:
        await message.answer(
            f"⚠️ {channel} was added to the list, <b>but it won't work yet:</b>\n\n"
            f"{problem}",
            reply_markup=await main_menu_kb(message.from_user.id),
        )
    else:
        await message.answer(
            f"✅ {channel} has been added to the force-join list (the bot is an admin there, so verification will work).",
            reply_markup=await main_menu_kb(message.from_user.id),
        )
    await message.answer("🔗 Force Join Channels", reply_markup=await _my_force_join_menu_kb(token))


@dp.callback_query(F.data.startswith("mfj_del:"))
async def on_mfj_delete(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    token = data.get("my_current_token")
    if not await _owned_bot_or_none(token, callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    channel = callback.data.split(":", 1)[1]
    await db.remove_force_join_channel(token, channel)
    await callback.message.edit_text(
        "🔗 <b>Force Join Channels</b>",
        reply_markup=await _my_force_join_menu_kb(token),
    )
    await callback.answer(f"{channel} removed.")


@dp.callback_query(F.data == "mb:reactions")
async def on_mb_reactions(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    token = data.get("my_current_token")
    if not await _owned_bot_or_none(token, callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(MyBotsFlow.waiting_reactions)
    await callback.message.edit_text(
        "😀 Send 1–20 reactions separated by spaces.\n"
        "Standard: <code>👍 🔥 ❤️</code>\n"
        "Premium custom emoji ID: <code>ce:1234567890123456789</code>\n\n"
        "You can mix both formats. Custom emoji IDs must be valid Telegram reaction IDs."
    )
    await callback.answer()


@dp.message(MyBotsFlow.waiting_reactions, ~F.text.startswith("/"))
async def mb_receive_reactions(message: Message, state: FSMContext):
    data = await state.get_data()
    token = data.get("my_current_token")
    row = await _owned_bot_or_none(token, message.from_user.id)
    if not row:
        await state.clear()
        return
    emojis = message.text.split()
    if not emojis or len(emojis) > 20 or any(x.startswith("ce:") and (not x[3:].isdigit() or x[3:] == "0") for x in emojis):
        await message.answer("Please send 1–20 valid reactions. Custom IDs use <code>ce:1234567890123456789</code>.")
        return
    emojis = list(dict.fromkeys(emojis))
    await db.set_reactions(token, row["owner_id"], emojis)
    await state.set_state(MyBotsFlow.menu)
    await message.answer(f"✅ Reactions updated: {' '.join(emojis)}", reply_markup=await main_menu_kb(message.from_user.id))
    row = await db.get_bot(token)
    await message.answer(f"⚙️ <b>@{row['bot_username']}</b>", reply_markup=_my_bot_menu_kb())


@dp.callback_query(F.data == "mb:restart")
async def on_mb_restart(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    token = data.get("my_current_token")
    row = await _owned_bot_or_none(token, callback.from_user.id)
    if not row:
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await worker_manager.stop_worker(token, delete_webhook=False)
    await worker_manager.start_worker(token, row["owner_id"])
    await callback.answer("🔄 Bot restarted successfully!", show_alert=True)
    status = "🟢 Running" if worker_manager.is_live(token) else "🔴 Stopped"
    await callback.message.edit_text(
        f"⚙️ <b>@{row['bot_username']}</b> ({status})\n\nWhat would you like to do?",
        reply_markup=_my_bot_menu_kb(),
    )


@dp.callback_query(F.data == "mb:removebot")
async def on_mb_removebot(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    token = data.get("my_current_token")
    row = await _owned_bot_or_none(token, callback.from_user.id)
    if not row:
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await callback.message.edit_text(
        f"⚠️ Are you sure you want to remove <b>@{row['bot_username']}</b>? "
        "This action cannot be undone.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    IKB(text="✅ Yes, Remove", callback_data="mb:removeconfirm"),
                    IKB(text="❌ No", callback_data="mb:menu"),
                ]
            ]
        ),
    )
    await callback.answer()


@dp.callback_query(F.data == "mb:removeconfirm")
async def on_mb_removeconfirm(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    token = data.get("my_current_token")
    row = await _owned_bot_or_none(token, callback.from_user.id)
    if not row:
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await db.remove_bot(token, row["owner_id"])
    await worker_manager.stop_worker(token)
    await state.clear()
    await callback.message.edit_text(f"🗑️ @{row['bot_username']} has been removed and stopped.")
    await callback.answer()


# ---------- Advanced Admin Panel ----------

premium_admin.register(dp)


def _admin_home_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [IKB(text="📊 Statistics", callback_data="adm:stats")],
            [IKB(text="🟢 Working Worker Bots", callback_data="adm:working")],
            [IKB(text="📈 Reaction Analytics & Health", callback_data="adm:analytics")],
            [
                IKB(text="📢 Broadcast Now", callback_data="adm:broadcast", style="success"),
                IKB(text="⏰ Schedule Broadcast", callback_data="adm:schedulebc"),
            ],
            [IKB(text="🗓️ Scheduled Broadcasts", callback_data="adm:schedulelist")],
            [
                IKB(text="🤖 Manage Worker Bots", callback_data="adm:managebots"),
                IKB(text="🔄 Restart All Workers", callback_data="adm:restartall", style="danger"),
            ],
            [
                IKB(text="🔍 Find User", callback_data="adm:finduser"),
                IKB(text="📋 Banned Users", callback_data="adm:bannedlist"),
            ],
            [
                IKB(text="🚫 Ban User", callback_data="adm:ban"),
                IKB(text="✅ Unban User", callback_data="adm:unban"),
            ],
            [IKB(text="💎 Premium Settings", callback_data="adm:premium", style="primary")],
            [supporters.directory_button()],
            [IKB(text="💰 Refer & Earn", callback_data="adm:refer", style="success")],
            [IKB(text="📥 Export Users", callback_data="adm:exportusers")],
            [IKB(text="🌐 Main Bot Force Join", callback_data="adm:mainfj")],
            [IKB(text="🔧 Maintenance Mode", callback_data="adm:maintenance", style="danger")],
            [IKB(text="✏️ Support Username", callback_data="adm:editsupport")],
            [IKB(text="📝 Bot Content & Messages", callback_data="adm:content")],
            [IKB(text="🎛️ Main Menu Builder", callback_data="adm:menu")],
            *([[IKB(text="🚀 Old → New Bot Migration", callback_data="adm:migration", style="success")]]
              if OLD_BOT_ID is not None else []),
            [IKB(text="❌ Close", callback_data="adm:close")],
        ]
    )


async def _show_admin_home(target, state: FSMContext, as_new: bool = False):
    """target: Message ya CallbackQuery.message - edit ya naya bhejta hai."""
    await state.set_state(None)
    text = "🛡️ <b>Advanced Admin Panel</b>\n\nWhat would you like to do?"
    if as_new:
        await target.answer(text, reply_markup=_admin_home_kb())
    else:
        await target.edit_text(text, reply_markup=_admin_home_kb())


def _admin_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [IKB(text="📝 Welcome Message", callback_data="adm:welcome")],
            [IKB(text="🔗 Force Join Channels", callback_data="adm:forcejoin")],
            [IKB(text="😀 Reactions", callback_data="adm:reactions")],
            [IKB(text="🔄 Restart Bot", callback_data="adm:restartbot")],
            [IKB(text="🗑️ Remove Bot", callback_data="adm:removebot")],
            [IKB(text="🔙 Back to Bot List", callback_data="adm:managebots")],
        ]
    )


async def _force_join_menu_kb(token: str) -> InlineKeyboardMarkup:
    channels = await db.list_force_join_channels(token)
    rows = [
        [IKB(text=f"❌ {ch}", callback_data=f"fj_del:{ch}")]
        for ch in channels
    ]
    rows.append([IKB(text="➕ Add Channel", callback_data="fj_add")])
    rows.append([IKB(text="🔙 Back", callback_data="adm:botmenu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _main_fj_menu_kb() -> InlineKeyboardMarkup:
    channels = await db.list_main_force_join_channels()
    rows = [
        [IKB(text=f"❌ {ch}", callback_data=f"mainfj_del:{ch}")]
        for ch in channels
    ]
    rows.append([IKB(text="➕ Add Channel", callback_data="mainfj_add")])
    rows.append([IKB(text="🔙 Back", callback_data="adm:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.message(Command("admin"))
async def start_admin_panel(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        await message.answer("⛔ This command is available to administrators only.")
        return
    await _show_admin_home(message, state, as_new=True)


@dp.message(F.text == BTN_ADMIN)
async def start_admin_panel_btn(message: Message, state: FSMContext):
    await start_admin_panel(message, state)


@dp.callback_query(F.data == "adm:home")
async def on_adm_home(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await _show_admin_home(callback.message, state)
    await callback.answer()


@dp.callback_query(F.data == "adm:close")
async def on_adm_close(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.delete()
    await callback.answer()


@dp.callback_query(F.data == "adm:content")
async def on_adm_content(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    current = await db.get_setting("main_welcome_message", "")
    status = "Custom welcome message is active." if current else "Default welcome message is active."
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [IKB(text="👋 Edit Welcome Message", callback_data="adm:content:welcome")],
        [IKB(text="🛠️ Edit Support Page", callback_data="adm:content:page:support")],
        [IKB(text="📖 Edit Instructions", callback_data="adm:content:page:guide")],
        [IKB(text="✨ Edit About Page", callback_data="adm:content:page:about")],
        [IKB(text="🔗 Welcome URL Buttons", callback_data="adm:content:buttons")],
        [IKB(text="👁️ Preview Current Welcome", callback_data="adm:content:preview")],
        [IKB(text="♻️ Reset Welcome", callback_data="adm:content:reset")],
        [IKB(text="🔙 Back", callback_data="adm:home")],
    ])
    await callback.message.edit_text(
        "📝 <b>Bot Content Studio</b>\\n\\n"
        + status + "\\n\\n"
        "Customize welcome, support and instruction pages, plus add URL buttons. "
        "Messages support Telegram HTML formatting: <code>&lt;b&gt;</code>, <code>&lt;i&gt;</code>, "
        "<code>&lt;u&gt;</code>, <code>&lt;s&gt;</code>, "
        "<code>&lt;code&gt;</code>, <code>&lt;pre&gt;</code>, links and "
        "Telegram custom emoji using <code>&lt;tg-emoji emoji-id=\"ID\"&gt;😀&lt;/tg-emoji&gt;</code>.",
        reply_markup=kb)
    await callback.answer()


@dp.callback_query(F.data == "adm:content:welcome")
async def on_adm_content_welcome(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(AdminPanelFlow.waiting_content_text)
    await callback.message.answer(
        "✍️ Send the complete new welcome message in HTML format. "
        "Your message will be validated and previewed before saving.\\n\\n"
        "Send /cancel to stop.")
    await callback.answer()


@dp.message(AdminPanelFlow.waiting_content_text, F.text)
async def receive_admin_content(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        await state.clear()
        return
    if message.text.strip() == "/cancel":
        await state.clear()
        await message.answer("Cancelled.")
        return
    try:
        preview = await message.answer(message.text)
    except TelegramAPIError as exc:
        await message.answer(
            "❌ Telegram couldn't parse this HTML. Please fix the formatting and send again.\\n"
            f"<code>{html.escape(str(exc))[:700]}</code>")
        return
    await state.update_data(content_draft=message.text, content_preview_id=preview.message_id)
    await state.set_state(None)
    await message.answer("Save this welcome message?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [IKB(text="💾 Save Message", callback_data="adm:content:save")],
            [IKB(text="✏️ Edit Again", callback_data="adm:content:welcome")],
            [IKB(text="❌ Cancel", callback_data="adm:content")],
        ]))


@dp.callback_query(F.data == "adm:content:save")
async def save_admin_content(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    data = await state.get_data()
    draft = data.get("content_draft")
    if not draft:
        await callback.answer("Draft expired. Please send the message again.", show_alert=True)
        return
    await db.set_setting("main_welcome_message", draft)
    await state.update_data(content_draft=None)
    await callback.message.edit_text("✅ Main bot welcome message saved successfully.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [IKB(text="📝 Content Studio", callback_data="adm:content")],
            [IKB(text="🔙 Admin Home", callback_data="adm:home")],
        ]))
    await callback.answer("Saved!")


@dp.callback_query(F.data == "adm:content:preview")
async def preview_admin_content(callback: CallbackQuery):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    custom = await db.get_setting("main_welcome_message", "")
    if not custom:
        await callback.answer("Default message is active.", show_alert=True)
        return
    try:
        await callback.message.answer(custom)
        await callback.answer("Preview sent below.")
    except TelegramAPIError as exc:
        await callback.answer(f"Preview failed: {str(exc)[:150]}", show_alert=True)


@dp.callback_query(F.data == "adm:content:reset")
async def reset_admin_content(callback: CallbackQuery):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await db.set_setting("main_welcome_message", "")
    await callback.answer("Welcome message reset to default.")
    await on_adm_content(callback, None)


# ----- Main Menu Builder -----

@dp.callback_query(F.data == "adm:menu")
async def on_admin_menu_builder(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    items = await _get_menu_config()
    lines = ["🎛️ <b>Main Menu Builder</b>", "", "Edit each button's emoji, visible name and row position.",
             "Keep action IDs unchanged so every button continues to work.", "",
             "<code>action | emoji | button name | row | on/off</code>"]
    for item in items:
        lines.append("<code>{} | {} | {} | {} | {}</code>".format(
            item["action"], html.escape(item.get("emoji", "")), html.escape(item.get("label", "")),
            item.get("row", 1), "on" if item.get("visible", True) else "off"))
    lines += ["", "Rows with the same number appear on the same row. Use row 1–8.",
              "Send the complete edited list. Example: <code>add | 🚀 | Add Bot | 1 | on</code>",
              "Reply <code>reset</code> to restore defaults."]
    await state.set_state(AdminPanelFlow.waiting_menu_config)
    await callback.message.answer("\n".join(lines), reply_markup=cancel_kb())
    await callback.answer()


@dp.message(AdminPanelFlow.waiting_menu_config, ~F.text.startswith("/"))
async def receive_admin_menu_config(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        await state.clear()
        return
    raw = (message.text or "").strip()
    if raw.lower() == "reset":
        await db.set_setting("main_menu_config", json.dumps(MENU_DEFAULTS, ensure_ascii=False))
        await state.clear()
        await message.answer("✅ Main menu restored to default layout.", reply_markup=await main_menu_kb(message.from_user.id))
        return
    parsed = {}
    errors = []
    for line_no, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        parts = [part.strip() for part in line.split("|", 4)]
        if len(parts) != 5:
            errors.append(f"Line {line_no}: expected 5 fields separated by |")
            continue
        action, emoji, label, row_text, visibility = parts
        if action not in MENU_ACTIONS:
            errors.append(f"Line {line_no}: unknown action '{action}'")
            continue
        if action in parsed:
            errors.append(f"Line {line_no}: duplicate action '{action}'")
            continue
        if not label or len(label) > 40:
            errors.append(f"Line {line_no}: button name must be 1–40 characters")
            continue
        try:
            row = int(row_text)
            if not 1 <= row <= 8:
                raise ValueError
        except ValueError:
            errors.append(f"Line {line_no}: row must be 1–8")
            continue
        if visibility.lower() not in {"on", "off"}:
            errors.append(f"Line {line_no}: visibility must be on or off")
            continue
        parsed[action] = {"action": action, "emoji": emoji[:16], "label": label,
                          "row": row, "visible": visibility.lower() == "on"}
    missing = MENU_ACTIONS - set(parsed)
    if missing:
        errors.append("Missing actions: " + ", ".join(sorted(missing)))
    if errors:
        await message.answer("❌ <b>Menu not saved.</b>\n" + "\n".join(f"• {html.escape(e)}" for e in errors[:12]) +
                             "\n\nPlease send the complete list again, or /cancel.")
        return
    await db.set_setting("main_menu_config", json.dumps(list(parsed.values()), ensure_ascii=False))
    await state.clear()
    await message.answer("✅ <b>Main menu updated.</b>\nButton actions are unchanged; new labels and row layout are active.",
                         reply_markup=await main_menu_kb(message.from_user.id))


# ----- Content Studio: editable pages and welcome URL buttons -----

_CONTENT_PAGE_DEFAULTS = {
    "support": ("support_page_message", "🛠️ <b>Support</b>\n\nQuestions, issues or feedback? Reach our team directly at <b>{support}</b>.\n\nWe reply as quickly as we can. Thank you for your patience 🙏"),
    "guide": ("guide_page_message", "ℹ️ <b>How It Works</b>\n\n<b>1. Add Worker Bot</b> — create a bot with @BotFather and submit its token.\n\n<b>2. Add to Channel or Group</b> — promote your worker bot to admin and grant permission to change message reactions.\n\n<b>3. Configure Reactions</b> — choose the reactions you want.\n\n✨ Your bot will react to eligible new posts automatically."),
    "about": ("about_page_message", "✨ <b>About {bot_name}</b>\n\nA Telegram automation platform for managing worker bots and automatic reactions.\n\nFor help, use the Support option."),
}

@dp.callback_query(F.data.in_({"adm:content:page:support", "adm:content:page:guide", "adm:content:page:about"}))
async def content_page_edit_start(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True); return
    page = callback.data.rsplit(":", 1)[-1]
    if page not in _CONTENT_PAGE_DEFAULTS:
        await callback.answer("Unknown page.", show_alert=True); return
    key, default = _CONTENT_PAGE_DEFAULTS[page]
    current = await db.get_setting(key, "")
    await state.update_data(content_page=page)
    await state.set_state(AdminPanelFlow.waiting_content_page)
    await callback.message.answer(
        f"✍️ Send the complete {page} page message as Telegram HTML.\n\n"
        f"Current: {current or default}\n\nSend /cancel to stop.")
    await callback.answer()

@dp.message(AdminPanelFlow.waiting_content_page, F.text)
async def content_page_receive(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        await state.clear(); return
    if message.text.strip() == "/cancel":
        await state.clear(); await message.answer("Cancelled."); return
    data = await state.get_data(); page = data.get("content_page")
    if page not in _CONTENT_PAGE_DEFAULTS:
        await state.clear(); await message.answer("Session expired."); return
    try:
        await message.answer(message.text, parse_mode="HTML")
    except TelegramAPIError as exc:
        await message.answer("❌ Invalid Telegram HTML. Fix the tags and resend.\n" + html.escape(str(exc))[:500]); return
    await state.update_data(content_page_draft=message.text)
    await state.set_state(None)
    await message.answer("Save this page?", reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [IKB(text="💾 Save Page", callback_data="adm:content:page:save")],
        [IKB(text="✏️ Edit Again", callback_data=f"adm:content:page:{page}")],
        [IKB(text="❌ Cancel", callback_data="adm:content")],
    ]))

@dp.callback_query(F.data == "adm:content:page:save")
async def content_page_save(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True); return
    data = await state.get_data(); page = data.get("content_page"); draft = data.get("content_page_draft")
    if page not in _CONTENT_PAGE_DEFAULTS or not draft:
        await callback.answer("Draft expired.", show_alert=True); return
    key, _ = _CONTENT_PAGE_DEFAULTS[page]
    await db.set_setting(key, draft)
    await state.update_data(content_page_draft=None)
    await callback.message.edit_text(f"✅ {page.title()} page saved.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [IKB(text="📝 Content Studio", callback_data="adm:content")],
        [IKB(text="🔙 Admin Home", callback_data="adm:home")],
    ]))
    await callback.answer("Saved!")

@dp.callback_query(F.data == "adm:content:buttons")
async def content_buttons_start(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True); return
    current = await db.get_setting("main_welcome_url_buttons", "")
    await state.set_state(AdminPanelFlow.waiting_content_buttons)
    await callback.message.answer(
        "🔗 Send one button per line in this format:\n"
        "<code>🌐 Website | https://example.com</code>\n"
        "<code>💬 Support | https://t.me/yourusername</code>\n\n"
        "Use an emoji in the label if desired. Send <code>none</code> to remove all buttons.\n"
        "Current configuration:\n" + (html.escape(current) if current else "(none)") + "\n\n/cancel to stop.",
        parse_mode="HTML")
    await callback.answer()

@dp.message(AdminPanelFlow.waiting_content_buttons, F.text)
async def content_buttons_receive(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        await state.clear(); return
    raw = message.text.strip()
    if raw == "/cancel":
        await state.clear(); await message.answer("Cancelled."); return
    if raw.lower() == "none": raw = ""
    valid = []
    for line in raw.splitlines():
        try:
            label, url = [part.strip() for part in line.split("|", 1)]
        except ValueError:
            await message.answer("❌ Invalid line. Use: <code>Button label | https://example.com</code>", parse_mode="HTML"); return
        if not label or len(label) > 64 or not (url.startswith("https://") or url.startswith("http://")):
            await message.answer("❌ Each label must be 1–64 characters and URL must start with http:// or https://."); return
        valid.append(f"{label} | {url}")
    if len(valid) > 8:
        await message.answer("❌ Maximum 8 URL buttons are supported."); return
    await state.update_data(content_buttons_draft="\n".join(valid))
    await state.set_state(None)
    await message.answer("Save these welcome buttons?\n" + (html.escape("\n".join(valid)) if valid else "All buttons will be removed."),
        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [IKB(text="💾 Save Buttons", callback_data="adm:content:buttons:save")],
            [IKB(text="✏️ Edit Again", callback_data="adm:content:buttons")],
            [IKB(text="❌ Cancel", callback_data="adm:content")],
        ]))

@dp.callback_query(F.data == "adm:content:buttons:save")
async def content_buttons_save(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True); return
    data = await state.get_data(); draft = data.get("content_buttons_draft")
    if draft is None:
        await callback.answer("Draft expired.", show_alert=True); return
    await db.set_setting("main_welcome_url_buttons", draft)
    await state.update_data(content_buttons_draft=None)
    await callback.message.edit_text("✅ Welcome URL buttons saved.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [IKB(text="📝 Content Studio", callback_data="adm:content")],
        [IKB(text="🔙 Admin Home", callback_data="adm:home")],
    ]))
    await callback.answer("Saved!")

# ----- Statistics -----

@dp.callback_query(F.data == "adm:migration")
async def on_admin_migration(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    enabled = (await db.get_setting("migration_enabled", "0")) == "1"
    link = await db.get_setting("migration_new_bot_link", "")
    msg = await db.get_setting("migration_message", "")
    status = "ON ✅" if enabled else "OFF ⛔"
    text = (
        "🚀 <b>Old → New Bot Migration</b>\n\n"
        f"Automatic /start announcement: <b>{status}</b>\n"
        f"New bot link: <code>{html.escape(link or 'Not set')}</code>\n"
        f"Custom message: {'Set ✅' if msg else 'Default message'}\n\n"
        "Set the new bot link and message, enable auto announcement, or send it to all existing users."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [IKB(text="🔗 Set New Bot Link", callback_data="adm:migration:link")],
        [IKB(text="✏️ Edit Announcement", callback_data="adm:migration:message")],
        [IKB(text=("⛔ Disable Auto Announcement" if enabled else "✅ Enable Auto Announcement"), callback_data="adm:migration:toggle")],
        [IKB(text="📣 Send to All Existing Users", callback_data="adm:migration:broadcast", style="success")],
        [IKB(text="👁️ Preview", callback_data="adm:migration:preview")],
        [IKB(text="🔙 Admin Home", callback_data="adm:home")],
    ])
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@dp.callback_query(F.data == "adm:migration:link")
async def migration_ask_link(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True); return
    await state.set_state(AdminPanelFlow.waiting_migration_link)
    await callback.message.answer("Send the new bot link, e.g. https://t.me/YourNewBot")
    await callback.answer()


@dp.message(AdminPanelFlow.waiting_migration_link, F.text)
async def migration_save_link(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id): return
    link = message.text.strip()
    if not re.fullmatch(r"https://t\.me/[A-Za-z0-9_]{5,32}/?", link):
        await message.answer("❌ Invalid link. Send a public bot link like https://t.me/YourNewBot")
        return
    await db.set_setting("migration_new_bot_link", link.rstrip("/"))
    await state.clear()
    await message.answer("✅ New bot link saved.", reply_markup=_admin_home_kb())


@dp.callback_query(F.data == "adm:migration:message")
async def migration_ask_message(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True); return
    await state.set_state(AdminPanelFlow.waiting_migration_message)
    await callback.message.answer("Send the announcement text. Telegram HTML formatting is supported. Send /cancel to cancel.")
    await callback.answer()


@dp.message(AdminPanelFlow.waiting_migration_message, F.text)
async def migration_save_message(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id): return
    if message.text.strip() == "/cancel":
        await state.clear(); await message.answer("Cancelled.", reply_markup=_admin_home_kb()); return
    try:
        await message.bot.send_message(message.chat.id, message.text, parse_mode="HTML")
    except TelegramAPIError as e:
        await message.answer(f"❌ Telegram rejected this message: {html.escape(str(e)[:300])}")
        return
    await db.set_setting("migration_message", message.text)
    await state.clear()
    await message.answer("✅ Migration announcement saved.", reply_markup=_admin_home_kb())


@dp.callback_query(F.data == "adm:migration:toggle")
async def migration_toggle(callback: CallbackQuery):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True); return
    current = (await db.get_setting("migration_enabled", "0")) == "1"
    link = (await db.get_setting("migration_new_bot_link", "")).strip()
    if not current and not link:
        await callback.answer("Pehle new bot link set karo.", show_alert=True); return
    await db.set_setting("migration_enabled", "0" if current else "1")
    await on_admin_migration(callback, FSMContext)


@dp.callback_query(F.data == "adm:migration:preview")
async def migration_preview(callback: CallbackQuery):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True); return
    link = (await db.get_setting("migration_new_bot_link", "")).strip()
    if not link:
        await callback.answer("Pehle new bot link set karo.", show_alert=True); return
    text = await db.get_setting("migration_message", "") or (
        "🚀 <b>We've upgraded our Auto Reaction Bot!</b>\n\n"
        "Move to our new, optimized version for faster reactions, per-channel settings, Smart Reactions, custom emoji support, edited-post reactions, analytics and advanced controls.\n\nTap below to open the new bot."
    )
    await callback.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🚀 Open New Bot", url=link)
    ]]))
    await callback.answer("Preview sent")


@dp.callback_query(F.data == "adm:migration:broadcast")
async def migration_broadcast(callback: CallbackQuery):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True); return
    link = (await db.get_setting("migration_new_bot_link", "")).strip()
    if not link:
        await callback.answer("Pehle new bot link set karo.", show_alert=True); return
    text = await db.get_setting("migration_message", "") or (
        "🚀 <b>We've upgraded our Auto Reaction Bot!</b>\n\n"
        "Move to our new, optimized version for faster reactions, per-channel settings, Smart Reactions, custom emoji support, edited-post reactions, analytics and advanced controls.\n\nTap below to open the new bot."
    )
    ids = await db.get_all_user_ids(exclude_banned=True)
    markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🚀 Open New Bot", url=link)]])
    sent = failed = 0
    await callback.answer("Broadcast started")
    status = await callback.message.answer(f"📣 Sending migration announcement to {len(ids)} users…")
    for uid in ids:
        try:
            await callback.bot.send_message(uid, text, reply_markup=markup, parse_mode="HTML")
            sent += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            try:
                await callback.bot.send_message(uid, text, reply_markup=markup, parse_mode="HTML"); sent += 1
            except TelegramAPIError:
                failed += 1
        except TelegramAPIError:
            failed += 1
        await asyncio.sleep(max(float(BROADCAST_DELAY_SECONDS), 0.05))
    await status.edit_text(f"✅ <b>Migration broadcast finished</b>\n\nDelivered: <b>{sent}</b>\nFailed/blocked: <b>{failed}</b>\nTotal: <b>{len(ids)}</b>")


@dp.callback_query(F.data == "adm:stats")
async def on_adm_stats(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    total_users = await db.count_users()
    banned_users = await db.count_banned_users()
    total_bots = await db.count_bots()
    active_bots = await db.count_active_bots()
    running = worker_manager.live_count()
    pending_bc = len(await db.get_pending_scheduled_broadcasts())
    maintenance = await db.get_setting("maintenance_mode", "off")
    maintenance_label = "🔴 ON" if maintenance == "on" else "🟢 OFF"
    text = (
        "📊 <b>Statistics</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Total Users: <b>{total_users}</b>\n"
        f"🚫 Banned Users: <b>{banned_users}</b>\n"
        f"🤖 Total Worker Bots: <b>{total_bots}</b>\n"
        f"🟢 Active (DB) Worker Bots: <b>{active_bots}</b>\n"
        f"⚡ Currently Running Workers: <b>{running}</b>\n"
        f"🗓️ Pending Scheduled Broadcasts: <b>{pending_bc}</b>\n"
        f"🔧 Maintenance Mode: <b>{maintenance_label}</b>"
    )
    await callback.message.edit_text(
        text,
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[IKB(text="🔙 Back", callback_data="adm:home")]]
        ),
    )
    await callback.answer()


_worker_scan = asyncio.Lock()


@dp.callback_query(F.data == "adm:working")
async def ask_worker_count(callback: CallbackQuery, state: FSMContext):
    uid = callback.from_user.id
    if not _admin_check(uid) or callback.message.chat.type != "private" or callback.message.chat.id != uid:
        return await callback.answer("Open /admin in your private chat.", show_alert=True)
    await state.set_state(AdminPanelFlow.waiting_worker_count)
    await callback.answer()
    await callback.message.edit_text(
        "🟢 <b>Working Worker Bots</b>\n\nHow many usernames do you need? Send a number like <b>100</b>. "
        "I’ll check Telegram connectivity and Premium access. Channel permissions may vary.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[IKB(text="🔙 Back", callback_data="adm:home")]]),
    )


@dp.message(AdminPanelFlow.waiting_worker_count, F.text, ~F.text.startswith("/"))
async def receive_worker_count(message: Message, state: FSMContext):
    uid = message.from_user.id
    if not _admin_check(uid) or message.chat.type != "private" or message.chat.id != uid:
        return
    raw = message.text.strip()
    if not re.fullmatch(r"[0-9]{1,9}", raw) or int(raw) < 1:
        return await message.answer("Send a positive whole number, for example 100.")
    if _worker_scan.locked():
        return await message.answer("A worker check is already running. Please try again shortly.")
    count = int(raw)
    async with _worker_scan:
        await state.clear()
        progress = await message.answer("🔎 Checking working bots…")
        try:
            names = await worker_manager.working_usernames(count)
        except Exception as exc:
            logger.warning("Worker check failed (%s)", type(exc).__name__)
            return await progress.edit_text("Could not check workers. Please try again from /admin.")
    caption = f"🟢 Working Worker Bots · {len(names)} of {count} requested"
    if len(names) < count:
        caption += "\nNo more eligible workers could be verified."
    if not names:
        return await progress.edit_text(caption, reply_markup=_worker_list_keyboard("", 0, 1))
    pages = _worker_list_pages(names)
    if len(pages) > 1:
        await state.update_data(worker_pages=pages)
        await message.answer_document(
            BufferedInputFile("\n".join(names).encode("utf-8"), filename="working_bots.txt"),
            caption="Full list of verified usernames",
        )
    await progress.edit_text(caption + "\nUse the copy icon on the list below to copy the usernames.")
    await message.answer(_worker_block(pages[0]), reply_markup=_worker_list_keyboard(pages[0], 0, len(pages)))


def _worker_list_pages(names):
    # Up to 100 maximum-length Telegram usernames easily fit in one code block.
    pages = []
    current = ""
    for name in names:
        if len(current) + len(name) + 1 > 4000:
            pages.append(current)
            current = ""
        current = f"{current}\n{name}" if current else name
    if current:
        pages.append(current)
    return pages


def _worker_block(listing):
    # Keep counts and navigation outside the clipboard payload.
    return f'<pre><code class="language-text">{html.escape(listing)}</code></pre>'


def _worker_list_keyboard(listing, page, total):
    rows = []
    if 0 < len(listing) <= 256:  # Telegram CopyTextButton limit
        label = "📋 Copy All" if total == 1 else "📋 Copy this page"
        rows.append([IKB(text=label, copy_text=CopyTextButton(text=listing))])
    if total > 1:
        nav = []
        if page:
            nav.append(IKB(text="‹ Previous", callback_data=f"adm:working:{page-1}"))
        if page + 1 < total:
            nav.append(IKB(text=f"Next › {page+2}/{total}", callback_data=f"adm:working:{page+1}"))
        rows.append(nav)
    rows.append([IKB(text="🔄 Check again", callback_data="adm:working"),
                 IKB(text="🔙 Admin Home", callback_data="adm:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.callback_query(F.data.regexp(r"^adm:working:[0-9]{1,9}$"))
async def working_page(callback: CallbackQuery, state: FSMContext):
    uid = callback.from_user.id
    if not _admin_check(uid) or callback.message.chat.type != "private" or callback.message.chat.id != uid:
        return await callback.answer("Open /admin in your private chat.", show_alert=True)
    pages = (await state.get_data()).get("worker_pages", [])
    index = int(callback.data.rsplit(":", 1)[1])
    if index >= len(pages):
        return await callback.answer("List expired. Run another check.", show_alert=True)
    await callback.answer()
    await callback.message.edit_text(_worker_block(pages[index]),
                                     reply_markup=_worker_list_keyboard(pages[index], index, len(pages)))


@dp.callback_query(F.data == "adm:analytics")
async def on_adm_analytics(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    try:
        data = await db.get_worker_analytics(days=7)
        health = await db.get_worker_health()
        total = data["success"] + data["failed"]
        rate = (data["success"] * 100 / total) if total else 0
        lines = [
            "📈 <b>Reaction Analytics & Health</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            "<b>Last 7 days</b>",
            f"✅ Successful reactions: <b>{data['success']:,}</b>",
            f"❌ Failed attempts: <b>{data['failed']:,}</b>",
            f"🎯 Success rate: <b>{rate:.1f}%</b>",
            f"💬 Tracked chats: <b>{data['chats']:,}</b>",
            "",
            "<b>Recent worker health</b>",
        ]
        if not health:
            lines.append("No reaction health events recorded yet.")
        for item in health[:8]:
            status = "🔴" if int(item.get("consecutive_failures") or 0) >= 3 else ("🟡" if item.get("last_error") else "🟢")
            token_tail = str(item.get("token", ""))[-6:]
            error = (item.get("last_error") or "Healthy").replace("<", "&lt;").replace(">", "&gt;")[:75]
            lines.append(f"{status} Worker …<code>{token_tail}</code> · Chat <code>{item.get('chat_id')}</code> · {error}")
        lines += ["", "Health status is based on actual reaction attempts. A chat with no new posts may not produce fresh health events."]
        await callback.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [IKB(text="🔄 Refresh", callback_data="adm:analytics")],
            [IKB(text="🔙 Admin Home", callback_data="adm:home")],
        ]))
    except Exception as e:
        logger.exception("Analytics dashboard failed")
        await callback.message.edit_text(
            "⚠️ Analytics could not be loaded. Make sure the complete Supabase schema/migration has been applied.\n\n"
            f"<code>{html.escape(str(e)[:300])}</code>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[IKB(text="🔙 Admin Home", callback_data="adm:home")]])
        )
    await callback.answer()


# ----- Broadcast (immediate) -----

# --- Coloured link buttons for broadcasts ---
# Format (admin bhejta hai): ek line = ek row, ek row me kai buttons "&&" se.
#   Text | URL | color        (color optional: green / blue / red / grey)

_COLOR_MAP = {
    "green": "success", "success": "success",
    "blue": "primary", "primary": "primary",
    "red": "danger", "danger": "danger",
    "grey": None, "gray": None, "normal": None, "plain": None,
}
_MAX_BTN_ROWS = 8
_MAX_BTN_PER_ROW = 3

BUTTON_PROMPT = (
    "🎨 <b>Add Buttons (optional)</b>\n\n"
    "Send the link buttons you want under this message, or tap <b>Skip Buttons</b>.\n\n"
    "<b>Format:</b> one row per line — <code>Text | URL | color</code>\n"
    "Put several buttons on the same row with <code>&amp;&amp;</code> (max 3 per row).\n\n"
    "<b>Colors:</b> 🟢 <code>green</code>  🔵 <code>blue</code>  🔴 <code>red</code>  "
    "⚪ <code>grey</code>  (color is optional)\n\n"
    "<b>Example:</b>\n"
    "<code>🚀 Join Channel | https://t.me/yourchannel | green\n"
    "💬 Support | @yoursupport | blue &amp;&amp; ❌ Close | https://example.com | red</code>\n\n"
    "ℹ️ Only link (URL) buttons are supported in broadcasts."
)


def _normalize_button_url(raw: str) -> str | None:
    u = raw.strip()
    if re.fullmatch(r"@[A-Za-z0-9_]{4,}", u):
        return f"https://t.me/{u[1:]}"
    if re.match(r"^(https?://|tg://)\S+$", u, re.IGNORECASE):
        return u
    if re.match(r"^(t\.me|telegram\.me)/\S+$", u, re.IGNORECASE):
        return "https://" + u
    return None


def _parse_broadcast_buttons(text: str) -> list[list[dict]]:
    """Admin ke text ko [[{text, url, style}, ...], ...] me badalta hai.
    Galat format par ValueError (readable message ke saath) raise karta hai."""
    rows: list[list[dict]] = []
    lines = [ln.strip() for ln in (text or "").strip().splitlines() if ln.strip()]
    if not lines:
        raise ValueError("No buttons found in your message.")
    if len(lines) > _MAX_BTN_ROWS:
        raise ValueError(f"Too many rows (max {_MAX_BTN_ROWS}).")
    for ln_no, line in enumerate(lines, start=1):
        chunks = [c for c in line.split("&&") if c.strip()]
        if len(chunks) > _MAX_BTN_PER_ROW:
            raise ValueError(f"Line {ln_no}: max {_MAX_BTN_PER_ROW} buttons per row.")
        row = []
        for chunk in chunks:
            parts = [p.strip() for p in chunk.split("|")]
            if len(parts) not in (2, 3) or not parts[0]:
                raise ValueError(f"Line {ln_no}: use the format  Text | URL | color")
            label, raw_url = parts[0], parts[1]
            if len(label) > 64:
                raise ValueError(f"Line {ln_no}: button text is too long (max 64 characters).")
            url = _normalize_button_url(raw_url)
            if not url:
                raise ValueError(
                    f"Line {ln_no}: “{raw_url}” is not a valid link. Use https://…, t.me/… or @username."
                )
            if len(parts) == 3 and parts[2]:
                key = parts[2].lower()
                if key not in _COLOR_MAP:
                    raise ValueError(
                        f"Line {ln_no}: unknown color “{parts[2]}”. Use green, blue, red or grey."
                    )
                style = _COLOR_MAP[key]
            else:
                style = auto_style(label)
            row.append({"text": label, "url": url, "style": style})
        if row:
            rows.append(row)
    if not rows:
        raise ValueError("No buttons found in your message.")
    return rows


def _buttons_to_markup(rows) -> InlineKeyboardMarkup | None:
    if not rows:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [IKB(text=b["text"], url=b["url"], style=b.get("style")) for b in row]
            for row in rows
        ]
    )


def _buttons_from_json(raw) -> list[list[dict]]:
    if not raw:
        return []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        return data if isinstance(data, list) else []
    except (ValueError, TypeError):
        logger.warning("Scheduled broadcast ke buttons JSON padh nahi paye, bina buttons ke bhej rahe hain.")
        return []


def _buttons_step_kb(skip_cb: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [IKB(text="⏭️ Skip Buttons", callback_data=skip_cb)],
            [IKB(text="🔙 Cancel", callback_data="adm:home")],
        ]
    )


async def _send_broadcast_preview(
    bot: Bot, chat_id: int, src_chat_id: int, src_message_id: int, rows, skip_cb: str
) -> bool:
    """Admin ko exactly wahi message (buttons ke saath) dikhata hai jo users ko
    jayega. Telegram agar buttons reject kare (invalid URL etc.) to False."""
    try:
        await bot.copy_message(
            chat_id=chat_id,
            from_chat_id=src_chat_id,
            message_id=src_message_id,
            reply_markup=_buttons_to_markup(rows),
        )
        return True
    except TelegramAPIError as e:
        await bot.send_message(
            chat_id,
            f"❌ Telegram rejected this message/buttons:\n<code>{html.escape(str(e))}</code>\n\n"
            "Please fix the buttons and send them again, or tap <b>Skip Buttons</b>.",
            reply_markup=_buttons_step_kb(skip_cb),
        )
        return False


async def _run_broadcast(
    bot: Bot,
    src_chat_id: int,
    src_message_id: int,
    status_message: Message,
    reply_markup: InlineKeyboardMarkup | None = None,
):
    user_ids = await db.get_all_user_ids(exclude_banned=True)
    total = len(user_ids)
    sent = 0
    failed = 0
    for i, uid in enumerate(user_ids, start=1):
        try:
            await bot.copy_message(
                chat_id=uid, from_chat_id=src_chat_id, message_id=src_message_id, reply_markup=reply_markup
            )
            sent += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            try:
                await bot.copy_message(
                    chat_id=uid, from_chat_id=src_chat_id, message_id=src_message_id, reply_markup=reply_markup
                )
                sent += 1
            except TelegramAPIError:
                failed += 1
        except (TelegramForbiddenError, TelegramBadRequest):
            failed += 1
        except TelegramAPIError:
            failed += 1

        if status_message and (i % 25 == 0 or i == total):
            try:
                await status_message.edit_text(
                    f"📤 Broadcasting... {i}/{total}\n✅ Sent: {sent} | ❌ Failed: {failed}"
                )
            except TelegramAPIError:
                pass

        await asyncio.sleep(BROADCAST_DELAY_SECONDS)

    return sent, failed, total


@dp.callback_query(F.data == "adm:broadcast")
async def on_adm_broadcast(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    total_users = await db.count_users()
    await state.set_state(BroadcastFlow.waiting_content)
    await callback.message.edit_text(
        f"📢 <b>Broadcast Now</b>\n\n"
        f"This message will be delivered instantly to <b>{total_users}</b> users "
        "who have started this bot.\n\n"
        "Send the content you want to broadcast — <b>text, photo, video, "
        "document, audio, voice or GIF</b>. It will be delivered exactly as "
        "sent, including captions and buttons.\n\n"
        f"To cancel, send {BTN_CANCEL}.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[IKB(text="🔙 Cancel", callback_data="adm:home")]]
        ),
    )
    await callback.answer()


@dp.message(BroadcastFlow.waiting_content, F.text == BTN_CANCEL)
async def broadcast_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("❌ Broadcast cancelled.", reply_markup=await main_menu_kb(message.from_user.id))


@dp.message(BroadcastFlow.waiting_content)
async def receive_broadcast_content(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        return
    await state.update_data(bc_chat_id=message.chat.id, bc_message_id=message.message_id, bc_buttons=[])
    await state.set_state(BroadcastFlow.waiting_buttons)
    await message.answer(BUTTON_PROMPT, reply_markup=_buttons_step_kb("bc:skipbtn"))


async def _bc_show_preview_and_confirm(bot: Bot, chat_id: int, state: FSMContext):
    data = await state.get_data()
    rows = data.get("bc_buttons") or []
    ok = await _send_broadcast_preview(
        bot, chat_id, data["bc_chat_id"], data["bc_message_id"], rows, skip_cb="bc:skipbtn"
    )
    if not ok:
        return  # state waiting_buttons me hi rehta hai, admin dobara bhej sakta hai
    await state.set_state(BroadcastFlow.waiting_confirm)
    total_users = await db.count_users()
    btn_note = f" with <b>{sum(len(r) for r in rows)}</b> button(s)" if rows else ""
    await bot.send_message(
        chat_id,
        f"👆 This is your preview{btn_note}. It will be sent to <b>{total_users}</b> users — please confirm:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    IKB(text="✅ Send to All", callback_data="bc:send"),
                    IKB(text="❌ Cancel", callback_data="bc:cancel"),
                ]
            ]
        ),
    )


@dp.message(BroadcastFlow.waiting_buttons, F.text == BTN_CANCEL)
async def broadcast_buttons_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("❌ Broadcast cancelled.", reply_markup=await main_menu_kb(message.from_user.id))


@dp.callback_query(BroadcastFlow.waiting_buttons, F.data == "bc:skipbtn")
async def on_bc_skip_buttons(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.update_data(bc_buttons=[])
    await callback.answer()
    await _bc_show_preview_and_confirm(callback.message.bot, callback.message.chat.id, state)


@dp.message(BroadcastFlow.waiting_buttons, F.text)
async def receive_broadcast_buttons(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        return
    try:
        rows = _parse_broadcast_buttons(message.text)
    except ValueError as e:
        await message.answer(
            f"❌ {html.escape(str(e))}\n\nPlease send the buttons again, or tap <b>Skip Buttons</b>.",
            reply_markup=_buttons_step_kb("bc:skipbtn"),
        )
        return
    await state.update_data(bc_buttons=rows)
    await _bc_show_preview_and_confirm(message.bot, message.chat.id, state)


@dp.callback_query(BroadcastFlow.waiting_buttons, F.data == "bc:cancel")
@dp.callback_query(BroadcastFlow.waiting_confirm, F.data == "bc:cancel")
async def on_bc_cancel(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text("❌ Broadcast cancelled.")
    await callback.answer()


@dp.callback_query(BroadcastFlow.waiting_confirm, F.data == "bc:send")
async def on_bc_send(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return

    data = await state.get_data()
    src_chat_id = data.get("bc_chat_id")
    src_message_id = data.get("bc_message_id")
    bc_markup = _buttons_to_markup(data.get("bc_buttons"))
    await state.clear()

    total = await db.count_users()
    await callback.message.edit_text(f"📤 Starting broadcast... 0/{total}")
    await callback.answer()

    bot = callback.message.bot
    sent, failed, total = await _run_broadcast(
        bot, src_chat_id, src_message_id, callback.message, reply_markup=bc_markup
    )

    await callback.message.edit_text(
        f"✅ <b>Broadcast complete</b>\n\n"
        f"👤 Total: {total}\n"
        f"✅ Sent: {sent}\n"
        f"❌ Failed (blocked or deleted accounts): {failed}",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[IKB(text="🔙 Admin Home", callback_data="adm:home")]]
        ),
    )


# ----- Schedule Broadcast -----

def _parse_schedule_datetime(text: str) -> datetime | None:
    """Supports '+30m' / '+2h' / '+1d' relative offsets, or an absolute
    'YYYY-MM-DD HH:MM' UTC datetime."""
    text = text.strip()
    m = re.fullmatch(r"\+(\d+)\s*([mhd])", text, re.IGNORECASE)
    if m:
        amount = int(m.group(1))
        unit = m.group(2).lower()
        delta = {
            "m": timedelta(minutes=amount),
            "h": timedelta(hours=amount),
            "d": timedelta(days=amount),
        }[unit]
        return datetime.now(timezone.utc) + delta

    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(text, fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


@dp.callback_query(F.data == "adm:schedulebc")
async def on_adm_schedulebc(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(ScheduleBroadcastFlow.waiting_content)
    await callback.message.edit_text(
        "⏰ <b>Schedule Broadcast</b>\n\n"
        "First, send the message you want to schedule — <b>text, photo, "
        "video, document</b> or anything else.\n\n"
        f"To cancel, send {BTN_CANCEL}.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[IKB(text="🔙 Cancel", callback_data="adm:home")]]
        ),
    )
    await callback.answer()


@dp.message(ScheduleBroadcastFlow.waiting_content, F.text == BTN_CANCEL)
async def schedulebc_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("❌ Schedule cancelled.", reply_markup=await main_menu_kb(message.from_user.id))


@dp.message(ScheduleBroadcastFlow.waiting_content)
async def receive_schedulebc_content(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        return
    await state.update_data(sbc_chat_id=message.chat.id, sbc_message_id=message.message_id, sbc_buttons=[])
    await state.set_state(ScheduleBroadcastFlow.waiting_buttons)
    await message.answer(BUTTON_PROMPT, reply_markup=_buttons_step_kb("sbc:skipbtn"))


async def _sbc_preview_then_ask_time(bot: Bot, chat_id: int, state: FSMContext):
    data = await state.get_data()
    rows = data.get("sbc_buttons") or []
    ok = await _send_broadcast_preview(
        bot, chat_id, data["sbc_chat_id"], data["sbc_message_id"], rows, skip_cb="sbc:skipbtn"
    )
    if not ok:
        return
    await state.set_state(ScheduleBroadcastFlow.waiting_datetime)
    await bot.send_message(
        chat_id,
        "🕒 <b>When should it be sent?</b>\n\n"
        "Send one of the following formats (time is in UTC):\n"
        "• <code>+30m</code> — in 30 minutes\n"
        "• <code>+2h</code> — in 2 hours\n"
        "• <code>+1d</code> — in 1 day\n"
        "• <code>2026-08-25 14:30</code> — exact date and time (UTC)",
        reply_markup=cancel_kb(),
    )


@dp.message(ScheduleBroadcastFlow.waiting_buttons, F.text == BTN_CANCEL)
async def schedulebc_buttons_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("❌ Schedule cancelled.", reply_markup=await main_menu_kb(message.from_user.id))


@dp.callback_query(ScheduleBroadcastFlow.waiting_buttons, F.data == "sbc:skipbtn")
async def on_sbc_skip_buttons(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.update_data(sbc_buttons=[])
    await callback.answer()
    await _sbc_preview_then_ask_time(callback.message.bot, callback.message.chat.id, state)


@dp.message(ScheduleBroadcastFlow.waiting_buttons, F.text)
async def receive_schedulebc_buttons(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        return
    try:
        rows = _parse_broadcast_buttons(message.text)
    except ValueError as e:
        await message.answer(
            f"❌ {html.escape(str(e))}\n\nPlease send the buttons again, or tap <b>Skip Buttons</b>.",
            reply_markup=_buttons_step_kb("sbc:skipbtn"),
        )
        return
    await state.update_data(sbc_buttons=rows)
    await _sbc_preview_then_ask_time(message.bot, message.chat.id, state)


@dp.message(ScheduleBroadcastFlow.waiting_datetime, F.text == BTN_CANCEL)
async def schedulebc_datetime_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("❌ Schedule cancelled.", reply_markup=await main_menu_kb(message.from_user.id))


@dp.message(ScheduleBroadcastFlow.waiting_datetime, ~F.text.startswith("/"))
async def receive_schedulebc_datetime(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        return
    dt = _parse_schedule_datetime(message.text)
    if not dt or dt <= datetime.now(timezone.utc):
        await message.answer(
            "❌ That time couldn't be understood or is in the past. Please use one of these formats:\n"
            "<code>+30m</code>, <code>+2h</code>, <code>+1d</code> or <code>YYYY-MM-DD HH:MM</code>"
        )
        return
    await state.update_data(sbc_datetime_iso=dt.isoformat())
    await state.set_state(ScheduleBroadcastFlow.waiting_confirm)
    total_users = await db.count_users()
    await message.answer(
        f"👆 This message will be sent automatically on <b>{dt.strftime('%Y-%m-%d %H:%M UTC')}</b> "
        f"to <b>{total_users}</b> users. Please confirm:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    IKB(text="✅ Confirm Schedule", callback_data="sbc:confirm"),
                    IKB(text="❌ Cancel", callback_data="sbc:cancel"),
                ]
            ]
        ),
    )


@dp.callback_query(ScheduleBroadcastFlow.waiting_confirm, F.data == "sbc:cancel")
async def on_sbc_cancel(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text("❌ Schedule cancelled.")
    await callback.message.answer("👇 Menu:", reply_markup=await main_menu_kb(callback.from_user.id))
    await callback.answer()


@dp.callback_query(ScheduleBroadcastFlow.waiting_confirm, F.data == "sbc:confirm")
async def on_sbc_confirm(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    data = await state.get_data()
    await state.clear()
    bc_id = await db.add_scheduled_broadcast(
        content_chat_id=data["sbc_chat_id"],
        content_message_id=data["sbc_message_id"],
        scheduled_at_iso=data["sbc_datetime_iso"],
        created_by=callback.from_user.id,
        buttons_json=json.dumps(data.get("sbc_buttons"), ensure_ascii=False) if data.get("sbc_buttons") else None,
    )
    await callback.message.edit_text(
        f"✅ <b>Broadcast #{bc_id} scheduled</b>\n\n"
        "🗓️ You can review or cancel it anytime from Scheduled Broadcasts.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[IKB(text="🔙 Admin Home", callback_data="adm:home")]]
        ),
    )
    await callback.message.answer("👇 Menu:", reply_markup=await main_menu_kb(callback.from_user.id))
    await callback.answer()


@dp.callback_query(F.data == "adm:schedulelist")
async def on_adm_schedulelist(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    rows = await db.get_pending_scheduled_broadcasts()
    if not rows:
        await callback.message.edit_text(
            "🗓️ <b>Scheduled Broadcasts</b>\n\nThere are no pending schedules right now.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[IKB(text="🔙 Back", callback_data="adm:home")]]
            ),
        )
        await callback.answer()
        return

    lines = ["🗓️ <b>Scheduled Broadcasts</b>\n"]
    buttons = []
    for r in rows:
        when = r["scheduled_at"]
        lines.append(f"• #{r['id']} — {when}")
        buttons.append(
            [IKB(text=f"❌ Cancel #{r['id']}", callback_data=f"sbc_cancel:{r['id']}")]
        )
    buttons.append([IKB(text="🔙 Back", callback_data="adm:home")])
    await callback.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()


@dp.callback_query(F.data.startswith("sbc_cancel:"))
async def on_sbc_cancel_item(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    bc_id = int(callback.data.split(":")[1])
    ok = await db.cancel_scheduled_broadcast(bc_id)
    await callback.answer("✅ Schedule cancelled." if ok else "⚠️ This broadcast was already sent or cancelled.", show_alert=True)
    await on_adm_schedulelist(callback, state)


async def scheduled_broadcast_worker(bot: Bot):
    """Background loop — pending scheduled broadcasts ko unke time par bhejta hai."""
    while True:
        try:
            due = await db.get_due_scheduled_broadcasts()
            for item in due:
                try:
                    sent, failed, total = await _run_broadcast(
                        bot,
                        item["content_chat_id"],
                        item["content_message_id"],
                        status_message=None,
                        reply_markup=_buttons_to_markup(_buttons_from_json(item.get("buttons"))),
                    )
                    await db.mark_broadcast_sent(item["id"], sent, failed, status="sent")
                    logger.info(f"Scheduled broadcast #{item['id']} sent: {sent}/{total} (failed {failed})")
                except Exception as e:
                    logger.exception(f"Scheduled broadcast #{item['id']} failed: {e}")
                    await db.mark_broadcast_sent(item["id"], 0, 0, status="failed")
        except Exception as e:
            logger.exception(f"Scheduled broadcast worker loop error: {e}")
        await asyncio.sleep(SCHEDULE_CHECK_INTERVAL_SECONDS)


# ----- Manage worker bots (list of ALL bots in the system) -----

@dp.callback_query(F.data == "adm:managebots")
async def on_adm_managebots(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return

    rows = await db.get_all_bots()
    if not rows:
        await callback.message.edit_text(
            "No worker bots have been added yet.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[IKB(text="🔙 Back", callback_data="adm:home")]]
            ),
        )
        await callback.answer()
        return

    await state.set_state(AdminPanelFlow.choosing_bot)
    await state.update_data(bot_tokens=[r["token"] for r in rows])
    await callback.message.edit_text(
        "🤖 <b>Manage Worker Bots</b>\n\nWhich bot would you like to manage?",
        reply_markup=_bot_list_kb(rows, prefix="adm_pick", back_cb="adm:home"),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("adm_pick:"))
async def on_pick_bot(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    idx = int(callback.data.split(":")[1])
    data = await state.get_data()
    tokens = data.get("bot_tokens", [])
    if idx >= len(tokens):
        await callback.answer("Invalid selection.", show_alert=True)
        return

    token = tokens[idx]
    row = await db.get_bot(token)
    await state.update_data(current_token=token)
    await state.set_state(AdminPanelFlow.menu)
    status = "🟢 Running" if worker_manager.is_live(token) else "🔴 Stopped"
    await callback.message.edit_text(
        f"⚙️ <b>Managing @{row['bot_username']}</b> ({status})\n"
        f"Owner ID: <code>{row['owner_id']}</code>\n\nWhat would you like to do?",
        reply_markup=_admin_menu_kb(),
    )
    await callback.answer()


@dp.callback_query(F.data == "adm:botmenu")
async def on_admin_menu_back(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    data = await state.get_data()
    token = data.get("current_token")
    row = await db.get_bot(token)
    if not row:
        await _show_admin_home(callback.message, state)
        await callback.answer()
        return
    await state.set_state(AdminPanelFlow.menu)
    status = "🟢 Running" if worker_manager.is_live(token) else "🔴 Stopped"
    await callback.message.edit_text(
        f"⚙️ <b>Managing @{row['bot_username']}</b> ({status})\n\nWhat would you like to do?",
        reply_markup=_admin_menu_kb(),
    )
    await callback.answer()


@dp.callback_query(F.data == "adm:welcome")
async def on_admin_welcome(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(AdminPanelFlow.waiting_welcome_text)
    await callback.message.edit_text(
        "📝 Send your new welcome message.\n\n"
        "Tip: write <code>{bot_name}</code> and it will be replaced with the "
        "bot's username automatically. HTML tags such as &lt;b&gt; and &lt;i&gt; "
        "are supported."
    )
    await callback.answer()


@dp.message(AdminPanelFlow.waiting_welcome_text, ~F.text.startswith("/"))
async def receive_welcome_text(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        return
    data = await state.get_data()
    token = data.get("current_token")
    row = await db.get_bot(token)
    await db.set_welcome_message(token, row["owner_id"], message.text)
    await state.set_state(AdminPanelFlow.menu)
    await message.answer("✅ Welcome message updated successfully!", reply_markup=await main_menu_kb(message.from_user.id))
    row = await db.get_bot(token)
    await message.answer(f"⚙️ <b>Managing @{row['bot_username']}</b>", reply_markup=_admin_menu_kb())


@dp.callback_query(F.data == "adm:forcejoin")
async def on_admin_forcejoin(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    data = await state.get_data()
    token = data.get("current_token")
    await callback.message.edit_text(
        "🔗 <b>Force Join Channels</b>\n\n"
        "Users must join these channels before they can use the bot.\n"
        "⚠️ The worker bot must be an <b>admin</b> in each channel, otherwise "
        "the check will fail.",
        reply_markup=await _force_join_menu_kb(token),
    )
    await callback.answer()


@dp.callback_query(F.data == "fj_add")
async def on_fj_add(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(AdminPanelFlow.waiting_force_join_channel)
    await callback.message.edit_text(
        "Send the channel <b>@username</b> (for example <code>@mychannel</code>):"
    )
    await callback.answer()


@dp.message(AdminPanelFlow.waiting_force_join_channel, ~F.text.startswith("/"))
async def receive_force_join_channel(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        return
    data = await state.get_data()
    token = data.get("current_token")
    channel = _normalize_channel_input(message.text)
    if not channel or channel == "@":
        await message.answer("❌ We couldn't recognise that channel username or link. Please try again.")
        return

    problem = await _worker_channel_admin_problem(token, channel)
    await db.add_force_join_channel(token, channel)
    await state.set_state(AdminPanelFlow.menu)

    if problem:
        await message.answer(
            f"⚠️ {channel} was added to the list, <b>but it won't work yet:</b>\n\n"
            f"{problem}",
            reply_markup=await main_menu_kb(message.from_user.id),
        )
    else:
        await message.answer(
            f"✅ {channel} has been added to the force-join list (the bot is an admin there, so verification will work).",
            reply_markup=await main_menu_kb(message.from_user.id),
        )
    await message.answer("🔗 Force Join Channels", reply_markup=await _force_join_menu_kb(token))


@dp.callback_query(F.data.startswith("fj_del:"))
async def on_fj_delete(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    channel = callback.data.split(":", 1)[1]
    data = await state.get_data()
    token = data.get("current_token")
    await db.remove_force_join_channel(token, channel)
    await callback.message.edit_text(
        "🔗 <b>Force Join Channels</b>",
        reply_markup=await _force_join_menu_kb(token),
    )
    await callback.answer(f"{channel} removed.")


@dp.callback_query(F.data == "adm:reactions")
async def on_admin_reactions(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(AdminPanelFlow.waiting_reactions)
    await callback.message.edit_text(
        "😀 Send 1–20 reactions separated by spaces.\n"
        "Standard: <code>👍 🔥 ❤️</code>\n"
        "Premium custom emoji ID: <code>ce:1234567890123456789</code>\n\n"
        "You can mix both formats. Custom emoji IDs must be valid Telegram reaction IDs."
    )
    await callback.answer()


@dp.message(AdminPanelFlow.waiting_reactions, ~F.text.startswith("/"))
async def receive_reactions(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        return
    data = await state.get_data()
    token = data.get("current_token")
    row = await db.get_bot(token)
    emojis = message.text.split()
    if not emojis or len(emojis) > 20 or any(x.startswith("ce:") and (not x[3:].isdigit() or x[3:] == "0") for x in emojis):
        await message.answer("Please send 1–20 valid reactions. Custom IDs use <code>ce:1234567890123456789</code>.")
        return
    emojis = list(dict.fromkeys(emojis))
    await db.set_reactions(token, row["owner_id"], emojis)
    await state.set_state(AdminPanelFlow.menu)
    await message.answer(f"✅ Reactions updated: {' '.join(emojis)}", reply_markup=await main_menu_kb(message.from_user.id))
    row = await db.get_bot(token)
    await message.answer(f"⚙️ <b>Managing @{row['bot_username']}</b>", reply_markup=_admin_menu_kb())


@dp.callback_query(F.data == "adm:restartbot")
async def on_admin_restartbot(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    data = await state.get_data()
    token = data.get("current_token")
    row = await db.get_bot(token)
    if not row:
        await callback.answer("Bot not found.", show_alert=True)
        return
    await worker_manager.stop_worker(token, delete_webhook=False)
    await worker_manager.start_worker(token, row["owner_id"])
    await callback.answer("🔄 Bot restarted successfully!", show_alert=True)
    status = "🟢 Running" if worker_manager.is_live(token) else "🔴 Stopped"
    await callback.message.edit_text(
        f"⚙️ <b>Managing @{row['bot_username']}</b> ({status})\n\nWhat would you like to do?",
        reply_markup=_admin_menu_kb(),
    )


@dp.callback_query(F.data == "adm:restartall")
async def on_admin_restartall(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await callback.answer("🔄 Restarting workers...", show_alert=False)
    rows = await db.get_all_active_bots()

    async def _progress(n):
        try:
            await callback.message.edit_text(f"🔄 Restarting... {n}/{len(rows)}")
        except Exception:
            pass

    restarted = await worker_manager.restart_all(rows, progress_cb=_progress)
    live = worker_manager.live_count()
    await callback.message.edit_text(
        f"✅ <b>{restarted}</b> worker bots restarted — 🟢 live: <b>{live}</b>",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[IKB(text="🔙 Admin Home", callback_data="adm:home")]]
        ),
    )


@dp.callback_query(F.data == "adm:removebot")
async def on_admin_removebot(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    data = await state.get_data()
    token = data.get("current_token")
    row = await db.get_bot(token)
    await db.remove_bot(token, row["owner_id"])
    await worker_manager.stop_worker(token)
    await state.clear()
    await callback.message.edit_text(
        f"🗑️ @{row['bot_username']} has been removed and stopped.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[IKB(text="🔙 Admin Home", callback_data="adm:home")]]
        ),
    )
    await callback.answer()


# ----- Find User / Banned list -----

def _user_info_text(user: dict) -> str:
    username = f"@{user['username']}" if user.get("username") else "—"
    banned = "🚫 Banned" if user.get("is_banned") else "✅ Active"
    return (
        "🔍 <b>User Info</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 ID: <code>{user['user_id']}</code>\n"
        f"👤 Name: {user.get('first_name') or '—'}\n"
        f"🔗 Username: {username}\n"
        f"📅 Joined: {user.get('joined_at') or '—'}\n"
        f"🕒 Last Seen: {user.get('last_seen') or '—'}\n"
        f"📌 Status: <b>{banned}</b>"
    )


def _user_info_kb(user_id: int, is_banned: bool) -> InlineKeyboardMarkup:
    toggle = (
        IKB(text="✅ Unban", callback_data=f"adm_toggleban:{user_id}")
        if is_banned
        else IKB(text="🚫 Ban", callback_data=f"adm_toggleban:{user_id}")
    )
    return InlineKeyboardMarkup(inline_keyboard=[[toggle], [IKB(text="🔙 Back", callback_data="adm:home")]])


@dp.callback_query(F.data == "adm:finduser")
async def on_adm_finduser(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(AdminPanelFlow.waiting_user_lookup)
    await callback.message.edit_text("🔍 Send the numeric Telegram user ID of the user you want to look up:")
    await callback.answer()


@dp.message(AdminPanelFlow.waiting_user_lookup, ~F.text.startswith("/"))
async def receive_user_lookup(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        return
    try:
        uid = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Please send a valid numeric user ID.")
        return
    user = await db.get_user(uid)
    await state.clear()
    if not user:
        await message.answer(
            f"⚠️ User <code>{uid}</code> was not found in the database.",
            reply_markup=await main_menu_kb(message.from_user.id),
        )
        return
    await message.answer(_user_info_text(user), reply_markup=_user_info_kb(uid, bool(user.get("is_banned"))))


@dp.callback_query(F.data.startswith("adm_toggleban:"))
async def on_adm_toggleban(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    uid = int(callback.data.split(":")[1])
    user = await db.get_user(uid)
    if not user:
        await callback.answer("User not found.", show_alert=True)
        return
    new_state = not bool(user.get("is_banned"))
    await db.set_ban(uid, new_state)
    _ban_cache.clear()
    user["is_banned"] = new_state
    await callback.answer("✅ User banned." if new_state else "✅ User unbanned.")
    await callback.message.edit_text(_user_info_text(user), reply_markup=_user_info_kb(uid, new_state))


@dp.callback_query(F.data == "adm:bannedlist")
async def on_adm_bannedlist(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    users = await db.get_banned_users(limit=25)
    if not users:
        await callback.message.edit_text(
            "📋 <b>Banned Users</b>\n\nThere are no banned users right now.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[IKB(text="🔙 Back", callback_data="adm:home")]]
            ),
        )
        await callback.answer()
        return

    lines = ["📋 <b>Banned Users</b> (latest 25)\n"]
    buttons = []
    for u in users:
        uname = f"@{u['username']}" if u.get("username") else u.get("first_name") or "—"
        lines.append(f"• <code>{u['user_id']}</code> — {uname}")
        buttons.append(
            [IKB(text=f"✅ Unban {u['user_id']}", callback_data=f"adm_toggleban:{u['user_id']}")]
        )
    buttons.append([IKB(text="🔙 Back", callback_data="adm:home")])
    await callback.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()


# ----- Export Users -----

@dp.callback_query(F.data == "adm:exportusers")
async def on_adm_exportusers(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await callback.answer("📥 Preparing export...")
    users = await db.get_all_users()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["user_id", "username", "first_name", "joined_at", "last_seen", "is_banned"])
    for u in users:
        writer.writerow(
            [
                u.get("user_id"),
                u.get("username") or "",
                u.get("first_name") or "",
                u.get("joined_at") or "",
                u.get("last_seen") or "",
                u.get("is_banned"),
            ]
        )
    file_bytes = buf.getvalue().encode("utf-8")
    filename = f"users_export_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.csv"

    await callback.message.answer_document(
        BufferedInputFile(file_bytes, filename=filename),
        caption=f"📥 <b>{len(users)} users</b> exported.",
    )


# ----- Main Bot Force Join -----

@dp.callback_query(F.data == "adm:mainfj")
async def on_adm_mainfj(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await callback.message.edit_text(
        "🌐 <b>Main Bot Force Join</b>\n\n"
        "Every user must join these channels before they can use this "
        "<b>main bot</b>.\n"
        "⚠️ This bot must be an <b>admin</b> in each channel, otherwise the "
        "check will fail.",
        reply_markup=await _main_fj_menu_kb(),
    )
    await callback.answer()


@dp.callback_query(F.data == "mainfj_add")
async def on_mainfj_add(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(AdminPanelFlow.waiting_main_fj_channel)
    await callback.message.edit_text(
        "Send the channel <b>@username</b> or link (for example <code>@mychannel</code> "
        "or <code>https://t.me/mychannel</code>):"
    )
    await callback.answer()


@dp.message(AdminPanelFlow.waiting_main_fj_channel, ~F.text.startswith("/"))
async def receive_mainfj_channel(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        return
    channel = _normalize_channel_input(message.text)
    if not channel or channel == "@":
        await message.answer("❌ We couldn't recognise that channel username or link. Please try again.")
        return

    problem = await _channel_admin_problem(message.bot, channel)
    await db.add_main_force_join_channel(channel)
    await state.clear()

    if problem:
        await message.answer(
            f"⚠️ {channel} was added to the list, <b>but it won't work yet:</b>\n\n"
            f"{problem}\n\n"
            "Please fix this and test again with '✅ I've Joined' — until then, "
            "users will stay stuck on the force-join step.",
            reply_markup=await main_menu_kb(message.from_user.id),
        )
    else:
        await message.answer(
            f"✅ {channel} has been added to the main-bot force-join list (the bot is an admin there, so verification will work).",
            reply_markup=await main_menu_kb(message.from_user.id),
        )
    await message.answer("🌐 Main Bot Force Join", reply_markup=await _main_fj_menu_kb())


@dp.callback_query(F.data.startswith("mainfj_del:"))
async def on_mainfj_delete(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    channel = callback.data.split(":", 1)[1]
    await db.remove_main_force_join_channel(channel)
    await callback.message.edit_text("🌐 <b>Main Bot Force Join</b>", reply_markup=await _main_fj_menu_kb())
    await callback.answer(f"{channel} removed.")


# ----- Maintenance Mode -----

@dp.callback_query(F.data == "adm:maintenance")
async def on_adm_maintenance(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    current = await db.get_setting("maintenance_mode", "off")
    label = "🔴 ON (closed for users)" if current == "on" else "🟢 OFF (everything is running normally)"
    toggle_text = "🟢 Turn OFF" if current == "on" else "🔴 Turn ON"
    await callback.message.edit_text(
        f"🔧 <b>Maintenance Mode</b>\n\nCurrent status: <b>{label}</b>\n\n"
        "When ON, only admins can use the bot — everyone else sees the "
        "maintenance message.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [IKB(text=toggle_text, callback_data="adm:maintenance_toggle")],
                [IKB(text="🔙 Back", callback_data="adm:home")],
            ]
        ),
    )
    await callback.answer()


@dp.callback_query(F.data == "adm:maintenance_toggle")
async def on_adm_maintenance_toggle(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    current = await db.get_setting("maintenance_mode", "off")
    new_value = "off" if current == "on" else "on"
    await db.set_setting("maintenance_mode", new_value)
    _setting_cache.clear()
    await callback.answer("✅ Maintenance mode updated.")
    await on_adm_maintenance(callback, state)


# ----- Support username -----

@dp.callback_query(F.data == "adm:editsupport")
async def on_edit_support(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(AdminPanelFlow.waiting_support_username)
    current = await db.get_setting("support_username", DEFAULT_SUPPORT_USERNAME)
    await callback.message.edit_text(
        f"✏️ Current support username: <b>{current}</b>\n\n"
        "Send the new support username (for example <code>@mysupport</code>):"
    )
    await callback.answer()


@dp.message(AdminPanelFlow.waiting_support_username, ~F.text.startswith("/"))
async def receive_support_username(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        return
    username = message.text.strip()
    if not username.startswith("@"):
        username = "@" + username
    await db.set_setting("support_username", username)
    await state.clear()
    await message.answer(f"✅ Support username updated: {username}", reply_markup=await main_menu_kb(message.from_user.id))


# ----- Ban / Unban (direct via id) -----

@dp.callback_query(F.data == "adm:ban")
async def on_adm_ban(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(AdminPanelFlow.waiting_ban_id)
    await callback.message.edit_text("🚫 Send the numeric Telegram user ID of the user you want to ban:")
    await callback.answer()


@dp.message(AdminPanelFlow.waiting_ban_id, ~F.text.startswith("/"))
async def receive_ban_id(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        return
    try:
        uid = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Please send a valid numeric user ID.")
        return
    ok = await db.set_ban(uid, True)
    _ban_cache.clear()
    await state.clear()
    if ok:
        await message.answer(f"✅ User <code>{uid}</code> has been banned.", reply_markup=await main_menu_kb(message.from_user.id))
    else:
        await message.answer(
            f"⚠️ User <code>{uid}</code> was not found (they have never started this bot).",
            reply_markup=await main_menu_kb(message.from_user.id),
        )


@dp.callback_query(F.data == "adm:unban")
async def on_adm_unban(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(AdminPanelFlow.waiting_unban_id)
    await callback.message.edit_text("✅ Send the numeric Telegram user ID of the user you want to unban:")
    await callback.answer()


@dp.message(AdminPanelFlow.waiting_unban_id, ~F.text.startswith("/"))
async def receive_unban_id(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        return
    try:
        uid = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Please send a valid numeric user ID.")
        return
    ok = await db.set_ban(uid, False)
    _ban_cache.clear()
    await state.clear()
    if ok:
        await message.answer(f"✅ User <code>{uid}</code> has been unbanned.", reply_markup=await main_menu_kb(message.from_user.id))
    else:
        await message.answer(f"⚠️ User <code>{uid}</code> was not found in the database.", reply_markup=await main_menu_kb(message.from_user.id))


# =====================================================================
#  REFER & EARN
# =====================================================================
# Har user ka apna referral link hota hai: https://t.me/<main_bot>?start=ref_<id>
# Dost us link se join karke "qualify" kare (default: apna pehla worker bot add
# kare — config.REFERRAL_QUALIFY_EVENT) to referrer ke wallet me reward aata hai.
# Wallet se UPI withdrawal request hoti hai, admin ek tap me Paid / Reject karta hai.

_QUALIFY_ON_START = REFERRAL_QUALIFY_EVENT == "start"
_QUALIFY_TEXT = (
    "starts the bot through your link" if _QUALIFY_ON_START
    else "joins through your link and adds their first worker bot"
)
_UPI_RE = re.compile(r"^[A-Za-z0-9._\-]{2,64}@[A-Za-z][A-Za-z0-9.\-]{1,63}$")

_main_username_cache: dict[int, str | None] = {}


async def _main_bot_username(bot: Bot) -> str:
    # Each token has its own username; do not reuse the old bot's referral URL.
    if bot.id not in _main_username_cache:
        _main_username_cache[bot.id] = (await bot.get_me()).username
    return _main_username_cache[bot.id] or ""


def _inr(x) -> str:
    """₹30 / ₹2.5 / ₹1,250.75 — faltu .00 hata deta hai."""
    return "₹" + f"{float(x or 0):,.2f}".rstrip("0").rstrip(".")


def _parse_amount(raw: str, lo: float, hi: float) -> float | None:
    try:
        val = round(float(raw.strip().replace("₹", "").replace(",", "")), 2)
    except ValueError:
        return None
    return val if lo <= val <= hi else None


# ----- Referral reward (idempotent) -----

async def _try_credit_referral(bot: Bot, referred_user_id: int):
    """Referred user qualify kare to uske referrer ko reward. Kitni bhi baar
    call karo, reward ek hi baar milta hai (DB unique constraint)."""
    try:
        if not await db.get_ref_enabled():
            return
        u = await db.get_user(referred_user_id)
        referrer = (u or {}).get("referred_by")
        if not referrer or referrer == referred_user_id:
            return
        if await db.is_banned(referrer) or await db.is_banned(referred_user_id):
            return
        reward = await db.get_ref_reward()
        if reward <= 0:
            return
        if not await db.credit_referral(referrer, referred_user_id, reward):
            return  # pehle hi credit ho chuka

        stats = await db.get_ref_stats(referrer)
        who = html.escape((u or {}).get("first_name") or "Your friend")
        try:
            await bot.send_message(
                referrer,
                "🎉 <b>Referral reward!</b>\n\n"
                f"<b>{who}</b> joined through your link and got started.\n"
                f"➕ <b>{_inr(reward)}</b> added to your wallet\n"
                f"💳 Balance: <b>{_inr(stats['balance'])}</b>",
            )
        except TelegramAPIError as e:
            logger.warning(f"Referrer {referrer} ko reward notice nahi gaya: {e}")
    except Exception:
        logger.exception("Referral credit fail hua")


# ----- User screen -----

def _refer_hub_text(link: str, stats: dict, reward: float, min_wd: float) -> str:
    pending = max(stats["invited"] - stats["qualified"], 0)
    return (
        "💰 <b>Refer &amp; Earn</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Earn <b>{_inr(reward)}</b> for every friend who {_QUALIFY_TEXT}.\n\n"
        "🔗 <b>Your referral link</b>\n"
        f"<code>{link}</code>\n\n"
        "📊 <b>Your stats</b>\n"
        f"👥 Invited: <b>{stats['invited']}</b>\n"
        f"✅ Rewarded: <b>{stats['qualified']}</b>\n"
        f"⏳ Waiting to get started: <b>{pending}</b>\n"
        f"💵 Total earned: <b>{_inr(stats['earned'])}</b>\n"
        f"💳 Wallet balance: <b>{_inr(stats['balance'])}</b>\n\n"
        f"🏧 Minimum withdrawal: <b>{_inr(min_wd)}</b> (via UPI)"
    )


def _refer_hub_kb(link: str) -> InlineKeyboardMarkup:
    share_text = f"🔥 Automatic reactions on every post of your channel — try {BOT_NAME} 👇"
    share_url = (
        "https://t.me/share/url?url=" + quote(link, safe="") + "&text=" + quote(share_text, safe="")
    )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [IKB(text="📤 Share Link", url=share_url, style="primary")],
            [
                IKB(text="💸 Withdraw", callback_data="ref:withdraw", style="success"),
                IKB(text="📜 My Withdrawals", callback_data="ref:history"),
            ],
            [IKB(text="🔄 Refresh", callback_data="ref:home")],
        ]
    )


async def _refer_hub_payload(bot: Bot, user_id: int):
    if not await db.get_ref_enabled():
        return "💰 <b>Refer &amp; Earn</b>\n\nThe referral program is paused right now. Please check back soon.", None
    username = await _main_bot_username(bot)
    link = f"https://t.me/{username}?start=ref_{user_id}"
    stats = await db.get_ref_stats(user_id)
    reward = await db.get_ref_reward()
    min_wd = await db.get_min_withdraw()
    return _refer_hub_text(link, stats, reward, min_wd), _refer_hub_kb(link)


@dp.message(F.text == BTN_REFER)
async def on_refer(message: Message, state: FSMContext):
    await state.clear()
    text, kb = await _refer_hub_payload(message.bot, message.from_user.id)
    await message.answer(text, reply_markup=kb)


@dp.callback_query(F.data == "ref:home")
async def on_ref_home(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    text, kb = await _refer_hub_payload(callback.bot, callback.from_user.id)
    try:
        await callback.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest:
        pass  # "message is not modified" — kuch badla nahi
    await callback.answer("Updated ✅")


@dp.callback_query(F.data == "ref:history")
async def on_ref_history(callback: CallbackQuery):
    rows = await db.get_user_withdrawals(callback.from_user.id, 10)
    if not rows:
        await callback.answer("You haven't made any withdrawal request yet.", show_alert=True)
        return
    icons = {"pending": "⏳ Pending", "paid": "✅ Paid", "rejected": "❌ Rejected (refunded)"}
    lines = ["📜 <b>Your last withdrawals</b>\n"]
    for r in rows:
        lines.append(f"#{r['id']} • {_inr(r['amount'])} • {icons.get(r['status'], r['status'])}")
    await callback.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[IKB(text="🔙 Back", callback_data="ref:home")]]),
    )
    await callback.answer()


# ----- Withdraw -----

@dp.callback_query(F.data == "ref:withdraw")
async def on_ref_withdraw(callback: CallbackQuery, state: FSMContext):
    if not await db.get_ref_enabled():
        await callback.answer("The referral program is paused right now.", show_alert=True)
        return
    stats = await db.get_ref_stats(callback.from_user.id)
    min_wd = await db.get_min_withdraw()
    bal = stats["balance"]
    if bal <= 0 or bal < min_wd:
        await callback.answer(
            f"Minimum withdrawal is {_inr(min_wd)}. Your balance is {_inr(bal)}.", show_alert=True
        )
        return
    await callback.answer()
    await state.set_state(ReferFlow.waiting_upi)
    await callback.message.answer(
        f"💸 <b>Withdraw {_inr(bal)}</b>\n\n"
        "Send your <b>UPI ID</b> (example: <code>name@okhdfcbank</code>).\n"
        "Your full wallet balance will be requested.",
        reply_markup=cancel_kb(),
    )


def _withdrawal_admin_text(w: dict, user: dict | None) -> str:
    uname = f" (@{html.escape(user['username'])})" if user and user.get("username") else ""
    name = html.escape((user or {}).get("first_name") or "User")
    return (
        f"💸 <b>Withdrawal Request #{w['id']}</b>\n\n"
        f'👤 <a href="tg://user?id={w["user_id"]}">{name}</a>{uname}\n'
        f"🆔 <code>{w['user_id']}</code>\n"
        f"💵 Amount: <b>{_inr(w['amount'])}</b>\n"
        f"🏧 UPI: <code>{html.escape(w['upi_id'])}</code>"
    )


def _withdrawal_admin_kb(wid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                IKB(text="✅ Mark Paid", callback_data=f"wd:paid:{wid}"),
                IKB(text="❌ Reject & Refund", callback_data=f"wd:rej:{wid}"),
            ]
        ]
    )


@dp.message(ReferFlow.waiting_upi, F.text, ~F.text.startswith("/"))
async def receive_upi(message: Message, state: FSMContext):
    upi = message.text.strip()
    if not _UPI_RE.match(upi):
        await message.answer(
            "❌ That doesn't look like a valid UPI ID. Please send it like "
            "<code>name@okhdfcbank</code>, or tap Cancel."
        )
        return
    await state.clear()
    uid = message.from_user.id
    stats = await db.get_ref_stats(uid)
    amount = stats["balance"]
    min_wd = await db.get_min_withdraw()
    if amount <= 0 or amount < min_wd:
        await message.answer(
            f"⚠️ Your balance ({_inr(amount)}) is below the minimum ({_inr(min_wd)}).",
            reply_markup=await main_menu_kb(uid),
        )
        return
    wid = await db.request_withdrawal(uid, amount, upi)
    if not wid:
        await message.answer(
            "⚠️ Couldn't create the request (balance changed). Please try again.",
            reply_markup=await main_menu_kb(uid),
        )
        return
    await message.answer(
        f"✅ <b>Withdrawal requested!</b>\n\n"
        f"Request #{wid} • {_inr(amount)} → <code>{html.escape(upi)}</code>\n\n"
        "Our admin will review and pay you soon. You'll get a message here once it's done.",
        reply_markup=await main_menu_kb(uid),
    )
    w = {"id": wid, "user_id": uid, "amount": amount, "upi_id": upi}
    text = _withdrawal_admin_text(w, await db.get_user(uid))
    for admin_id in ADMIN_IDS:
        try:
            await message.bot.send_message(admin_id, text, reply_markup=_withdrawal_admin_kb(wid))
        except TelegramAPIError as e:
            logger.warning(f"Withdrawal notice admin {admin_id} ko nahi gaya: {e}")


@dp.callback_query(F.data.regexp(r"^wd:(paid|rej):\d+$"))
async def on_withdraw_action(callback: CallbackQuery):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    _, action, raw_id = callback.data.split(":")
    wid = int(raw_id)
    w = await db.get_withdrawal(wid)
    if not w:
        await callback.answer("Request not found.", show_alert=True)
        return
    paid = action == "paid"
    ok = await db.resolve_withdrawal(wid, "paid" if paid else "rejected")
    if not ok:
        await callback.answer("Already processed by another admin.", show_alert=True)
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest:
            pass
        return
    verdict = "✅ <b>PAID</b>" if paid else "❌ <b>REJECTED</b> (amount refunded to wallet)"
    try:
        await callback.message.edit_text(
            f"{callback.message.html_text}\n\n{verdict} by {html.escape(callback.from_user.full_name)}",
            reply_markup=None,
        )
    except TelegramBadRequest:
        pass
    await callback.answer("Done ✅")
    try:
        if paid:
            await callback.bot.send_message(
                w["user_id"],
                f"✅ <b>Withdrawal paid!</b>\n\n{_inr(w['amount'])} has been sent to "
                f"<code>{html.escape(w['upi_id'])}</code> (request #{wid}). Thank you! 🙏",
            )
        else:
            await callback.bot.send_message(
                w["user_id"],
                f"❌ <b>Withdrawal #{wid} was rejected.</b>\n\n{_inr(w['amount'])} has been "
                "returned to your wallet. Contact support if you have questions.",
            )
    except TelegramAPIError as e:
        logger.warning(f"User {w['user_id']} ko withdrawal result nahi gaya: {e}")


# ----- Admin: Refer & Earn settings -----

async def _admin_refer_card():
    enabled = await db.get_ref_enabled()
    reward = await db.get_ref_reward()
    min_wd = await db.get_min_withdraw()
    pending = await db.count_pending_withdrawals()
    when = "user /starts the bot" if _QUALIFY_ON_START else "user adds their first worker bot"
    text = (
        "💰 <b>Refer &amp; Earn — Admin</b>\n\n"
        f"Status: {'🟢 <b>ON</b>' if enabled else '🔴 <b>OFF</b>'}\n"
        f"🎁 Reward per referral: <b>{_inr(reward)}</b>\n"
        f"🏧 Minimum withdrawal: <b>{_inr(min_wd)}</b>\n"
        f"🎯 Referral qualifies when: <b>{when}</b>\n"
        f"⏳ Pending withdrawals: <b>{pending}</b>\n\n"
        "Changes apply instantly to new referrals. The qualify rule is set with the "
        "<code>REFERRAL_QUALIFY_EVENT</code> environment variable."
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                IKB(text="⛔ Turn OFF", callback_data="adm:ref_toggle")
                if enabled
                else IKB(text="✅ Turn ON", callback_data="adm:ref_toggle")
            ],
            [
                IKB(text="✏️ Set Reward", callback_data="adm:ref_reward"),
                IKB(text="✏️ Set Minimum", callback_data="adm:ref_min"),
            ],
            [IKB(text=f"💸 Pending Withdrawals ({pending})", callback_data="adm:wdlist")],
            [IKB(text="🔙 Back", callback_data="adm:home")],
        ]
    )
    return text, kb


@dp.callback_query(F.data == "adm:refer")
async def on_adm_refer(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(None)
    text, kb = await _admin_refer_card()
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@dp.callback_query(F.data == "adm:ref_toggle")
async def on_adm_ref_toggle(callback: CallbackQuery):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await db.set_ref_enabled(not await db.get_ref_enabled())
    text, kb = await _admin_refer_card()
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer("Updated ✅")


def _ref_cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[IKB(text="🔙 Cancel", callback_data="adm:refer")]])


@dp.callback_query(F.data == "adm:ref_reward")
async def on_adm_ref_reward(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(AdminPanelFlow.waiting_ref_reward)
    await callback.message.edit_text(
        f"🎁 Current reward: <b>{_inr(await db.get_ref_reward())}</b>\n\n"
        "Send the new reward per referral in rupees (e.g. <code>2</code> or <code>1.5</code>):",
        reply_markup=_ref_cancel_kb(),
    )
    await callback.answer()


@dp.message(AdminPanelFlow.waiting_ref_reward, ~F.text.startswith("/"))
async def receive_ref_reward(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        return
    val = _parse_amount(message.text, 0, 1000)
    if val is None:
        await message.answer("❌ Please send a number between 0 and 1000 (e.g. <code>2</code>).")
        return
    await db.set_ref_reward(val)
    await state.set_state(None)
    text, kb = await _admin_refer_card()
    await message.answer(f"✅ Reward set to {_inr(val)}.")
    await message.answer(text, reply_markup=kb)


@dp.callback_query(F.data == "adm:ref_min")
async def on_adm_ref_min(callback: CallbackQuery, state: FSMContext):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    await state.set_state(AdminPanelFlow.waiting_ref_min)
    await callback.message.edit_text(
        f"🏧 Current minimum withdrawal: <b>{_inr(await db.get_min_withdraw())}</b>\n\n"
        "Send the new minimum in rupees (e.g. <code>30</code>):",
        reply_markup=_ref_cancel_kb(),
    )
    await callback.answer()


@dp.message(AdminPanelFlow.waiting_ref_min, ~F.text.startswith("/"))
async def receive_ref_min(message: Message, state: FSMContext):
    if not _admin_check(message.from_user.id):
        return
    val = _parse_amount(message.text, 1, 100000)
    if val is None:
        await message.answer("❌ Please send a number between 1 and 100000 (e.g. <code>30</code>).")
        return
    await db.set_min_withdraw(val)
    await state.set_state(None)
    text, kb = await _admin_refer_card()
    await message.answer(f"✅ Minimum withdrawal set to {_inr(val)}.")
    await message.answer(text, reply_markup=kb)


@dp.callback_query(F.data == "adm:wdlist")
async def on_adm_wdlist(callback: CallbackQuery):
    if not _admin_check(callback.from_user.id):
        await callback.answer("⛔ Permission denied.", show_alert=True)
        return
    rows = await db.get_pending_withdrawals(10)
    if not rows:
        await callback.answer("No pending withdrawals 🎉", show_alert=True)
        return
    await callback.answer()
    for w in rows:
        await callback.message.answer(
            _withdrawal_admin_text(w, await db.get_user(w["user_id"])),
            reply_markup=_withdrawal_admin_kb(w["id"]),
        )


# Custom menu labels are routed by stable action IDs, not by the displayed text.
@dp.message(F.text)
async def dispatch_custom_menu_button(message: Message, state: FSMContext):
    text = (message.text or "").strip()
    if not text:
        return
    current_state = await state.get_state()
    if current_state is not None:
        return
    items = await _get_menu_config()
    matched = None
    for item in items:
        if not item.get("visible", True):
            continue
        if item.get("action") == "admin" and not _admin_check(message.from_user.id):
            continue
        display = f"{str(item.get('emoji') or '').strip()} {str(item.get('label') or '').strip()}".strip()
        if text == display:
            matched = item.get("action")
            break
    if matched == "add":
        await start_add_bot(message, state)
    elif matched == "mybots":
        await on_my_bots(message, state)
    elif matched == "refer":
        await on_refer(message, state)
    elif matched == "support":
        await on_support(message)
    elif matched == "guide":
        await on_guide(message)
    elif matched == "admin":
        await start_admin_panel(message, state)


_workers_boot_task = None


async def _start_healthcheck_server():
    """Render (aur isi tarah ke free hosting) ko har web service ke liye
    ek PORT par HTTP response chahiye hota hai, warna wo bot ko 'dead'
    samajh kar band kar deta hai. Ye chhota sa server sirf isi purpose ke
    liye hai — bot ke asli kaam (polling) se koi lena dena nahi."""
    from aiohttp import web

    async def health(request):
        return web.Response(text="Reaction Bot Pro is running ✅")

    app = web.Application()
    app.router.add_get("/", health)
    worker_manager.register_routes(app)  # worker bots ke webhook updates
    runner = web.AppRunner(app, access_log=None)  # har webhook hit ka log nahi
    await runner.setup()
    port = int(os.getenv("PORT", "10000"))
    site = web.TCPSite(runner, host="0.0.0.0", port=port)
    await site.start()
    logger.info(f"Healthcheck server started on port {port}")


async def main():
    # Render ko port turant chahiye, isliye healthcheck server SABSE PEHLE
    # start hota hai (workers resume hone se pehle) aur PORT env ho ya na ho.
    try:
        await _start_healthcheck_server()
    except Exception as e:
        logger.error(f"Healthcheck server start nahi hua: {e!r}")

    await db.init_db()
    # Validate menu settings once on startup; menu keyboards also read live settings.
    await _get_menu_config()
    global OLD_BOT_ID, _workers_boot_task
    if ADMIN_IDS:
        logger.info("Admin Panel active for user id(s): %s", sorted(ADMIN_IDS))
    else:
        logger.warning("Admin panel locked. Set ADMIN_USER_ID or ADMIN_USER_IDS to enable it.")

    primary = (MAIN_BOT_TOKEN or "").strip()
    secondary = (NEW_BOT_TOKEN or "").strip()
    if not primary or primary.startswith("PASTE_"):
        raise RuntimeError("MAIN_BOT_TOKEN is missing")
    tokens = {"MAIN_BOT_TOKEN": primary}
    if secondary and not secondary.startswith("PASTE_"):
        if primary == secondary:
            raise RuntimeError("Use a different NEW_BOT_TOKEN or leave it empty for single-bot mode")
        tokens["NEW_BOT_TOKEN"] = secondary

    # Close every session even if Telegram authentication or schema validation fails.
    async with AsyncExitStack() as sessions:
        bots = []
        for name, token in tokens.items():
            try:
                client = Bot(token=token, default=DefaultBotProperties(parse_mode="HTML"))
                bots.append(await sessions.enter_async_context(client))
            except TokenValidationError:
                raise RuntimeError(f"Invalid {name} format. Check the token from BotFather.") from None
        identities = await asyncio.gather(*(bot.get_me() for bot in bots))
        if len({me.id for me in identities}) != len(bots):
            raise RuntimeError("MAIN_BOT_TOKEN and NEW_BOT_TOKEN must belong to different bots")

        # A single manager handles checkout itself and must never redirect to a migration target.
        OLD_BOT_ID = identities[0].id if len(bots) == 2 else None
        await access.initialize(identities[-1].username)
        logger.info("Starting %s mode. Premium checkout via @%s",
                    "dual-bot" if OLD_BOT_ID else "single-bot", identities[-1].username)

        for bot, me in zip(bots, identities):
            logger.info("Manager bot online: @%s (%s)", me.username, me.id)
            try:
                await bot.delete_webhook(drop_pending_updates=False)
            except TelegramAPIError as exc:
                logger.warning("Webhook removal failed for @%s: %s", me.username, exc)

        _workers_boot_task = asyncio.create_task(worker_manager.start_all_saved_workers())
        _spawn(scheduled_broadcast_worker(bots[0]))
        _spawn(worker_manager.keepalive_loop())
        _spawn(access.monitor(*reversed(bots)))
        _spawn(access.notify_existing(*reversed(bots)))
        await dp.start_polling(*bots, close_bot_session=False)


if __name__ == "__main__":
    asyncio.run(main())
