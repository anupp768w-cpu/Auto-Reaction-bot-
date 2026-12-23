"""
Worker Manager
--------------
Har worker bot (jo owner ne Add Bot se diya) ke liye reaction + force-join
+ welcome logic yahan hai.

Do modes (automatic):
1. WEBHOOK mode (Render/VPS par recommended, UNLIMITED worker bots):
   Ek hi shared Dispatcher + ek hi HTTP session sabhi worker bots ko
   handle karta hai. Har bot ke liye alag polling task NAHI chalta, isliye
   RAM/CPU kam lagta hai aur hazaaron bots chal sakte hain. Telegram har
   update seedha `POST /wh/<secret-path>` par bhejta hai.
   Ye tab on hota hai jab `WEBHOOK_BASE_URL` ya Render ka
   `RENDER_EXTERNAL_URL` (https) mil jaye.
2. POLLING mode (fallback): purane tarike se har bot ke liye alag polling
   task. `WORKER_MODE=polling` set karke zabardasti bhi use kar sakte ho.

Features:
- /start par force-join check, phir custom Welcome + Add-to-Channel/Group.
- channel_post / group messages par automatic reaction.
"""

import asyncio
import hashlib
import hmac
import logging
import os
import random
import re
import time

from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramRetryAfter,
    TelegramUnauthorizedError,
)
from aiogram.filters import Command
from aiogram.types import (
    Message,
    CallbackQuery,
    ReactionTypeEmoji,
    ReactionTypeCustomEmoji,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    Update,
)

import db
import access
import premium
from ui import IKB
from config import MAIN_BOT_TOKEN, ADMIN_USER_ID, ADMIN_USER_IDS

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("worker_manager")

# token -> {"task": asyncio.Task|None, "bot": Bot, "dp": Dispatcher,
#           "username": str, "mode": "webhook"|"polling"}
running_workers: dict[str, dict] = {}

# ---------- Mode / webhook settings ----------
def _detect_base_url() -> str:
    """Hosting platform ka public https URL apne aap dhoondta hai
    (Render, Railway, Koyeb, Fly.io, HF Spaces, Heroku) ya WEBHOOK_BASE_URL."""
    for key in ("WEBHOOK_BASE_URL", "RENDER_EXTERNAL_URL"):
        v = (os.getenv(key) or "").strip().rstrip("/")
        if v:
            return v if v.startswith("http") else "https://" + v
    for key in ("RAILWAY_PUBLIC_DOMAIN", "RAILWAY_STATIC_URL", "KOYEB_PUBLIC_DOMAIN", "SPACE_HOST"):
        v = (os.getenv(key) or "").strip().rstrip("/")
        if v:
            return v if v.startswith("http") else "https://" + v
    if os.getenv("FLY_APP_NAME"):
        return f"https://{os.getenv('FLY_APP_NAME').strip()}.fly.dev"
    if os.getenv("HEROKU_APP_NAME"):
        return f"https://{os.getenv('HEROKU_APP_NAME').strip()}.herokuapp.com"
    return ""


_BASE_URL = _detect_base_url()
_WORKER_MODE = os.getenv("WORKER_MODE", "auto").strip().lower()  # auto | webhook | polling
_WEBHOOK_ALLOWED_UPDATES = ["message", "channel_post", "edited_message", "edited_channel_post", "callback_query"]
_SECRET_KEY = (os.getenv("WEBHOOK_SECRET") or MAIN_BOT_TOKEN).encode()
_MAX_PARALLEL_UPDATES = int(os.getenv("MAX_PARALLEL_UPDATES", "150"))
_ACTIVATE_PARALLEL = int(os.getenv("WEBHOOK_ACTIVATE_PARALLEL", "15"))


def webhook_enabled() -> bool:
    if _WORKER_MODE == "polling":
        return False
    if _BASE_URL.startswith("https://"):
        return True
    if _WORKER_MODE == "webhook":
        logger.warning("WORKER_MODE=webhook hai par https WEBHOOK_BASE_URL/RENDER_EXTERNAL_URL nahi mila — polling use hoga.")
    return False


def is_live(token: str) -> bool:
    """Sach me chal raha hai? (webhook mode me set_webhook successful hona
    zaroori; polling mode me task zinda hona chahiye)."""
    info = running_workers.get(token)
    if not info:
        return False
    if info.get("mode") == "webhook":
        return bool(info.get("webhook_ok"))
    task = info.get("task")
    return task is not None and not task.done() and bool(info.get("polling_ok", True))


def live_count() -> int:
    return sum(1 for t in list(running_workers) if is_live(t))


def _hmac(label: str, token: str) -> str:
    return hmac.new(_SECRET_KEY, f"{label}:{token}".encode(), hashlib.sha256).hexdigest()


def _path_id(token: str) -> str:
    return _hmac("path", token)[:40]


def _header_secret(token: str) -> str:
    return _hmac("hdr", token)


_path_to_token: dict[str, str] = {}
_loaded = False                      # saved workers register ho chuke hain?
_shared_session: AiohttpSession | None = None
_shared_dp: Dispatcher | None = None
_update_sem = asyncio.Semaphore(_MAX_PARALLEL_UPDATES)
_bg_tasks: set = set()

# Hot-path (channel_post) par har baar Supabase call na ho, isliye chhota cache.
_ROW_TTL = 15.0
_row_cache: dict[str, tuple[float, dict | None]] = {}
_CHAT_CFG_TTL = 12.0
_chat_cfg_cache: dict[tuple[str, int], tuple[float, dict]] = {}


async def _verified_username(token: str) -> str | None:
    """Probe the registered client without changing its webhook or sending a reaction."""
    info = running_workers.get(token)
    if not info or not is_live(token) or not info.get("bot"):
        return None
    bot = info["bot"]
    try:
        identity = await bot.get_me(request_timeout=5)
        name = identity.username
        if not identity.is_bot or identity.id != bot.id or not name or not re.fullmatch(r"[A-Za-z0-9_]{1,32}", name):
            return None
        hook = await bot.get_webhook_info(request_timeout=5)
        expected = _webhook_url(token) if info["mode"] == "webhook" else ""
        if hook.url != expected or running_workers.get(token) is not info or not is_live(token):
            return None
    except (TelegramAPIError, OSError, asyncio.TimeoutError):
        return None
    return name


async def working_usernames(limit: int) -> list[str]:
    """Return up to limit distinct, currently reachable and eligible workers."""
    rows = await db.get_all_active_bots()
    allowed = (await premium.paid_user_ids() | access.ADMINS) if access.premium_required else None
    candidates = [r["token"] for r in rows if r.get("owner_id") and is_live(r["token"])
                  and (allowed is None or int(r["owner_id"]) in allowed)]
    names = {}
    # Stop as soon as the requested number is found, with bounded Telegram traffic.
    start = 0
    while start < len(candidates) and len(names) < limit:
        batch = candidates[start:start + min(10, limit - len(names))]
        start += len(batch)
        for username in await asyncio.gather(*(_verified_username(token) for token in batch)):
            if username:
                names.setdefault(username.lower(), "@" + username)
    return list(names.values())


async def _get_row_cached(token: str):
    now = time.monotonic()
    hit = _row_cache.get(token)
    if hit and now - hit[0] < _ROW_TTL:
        return hit[1]
    row = await db.get_bot(token)
    _row_cache[token] = (now, row)
    return row


async def _db_retry(fn, *args):
    """DB call fail ho (stale connection / network blip) to Supabase client
    reset karke ek baar dobara try karta hai. Pehle ek toota hua connection
    reaction aur /start dono band kar deta tha jab tak bot restart na ho."""
    try:
        return await fn(*args)
    except Exception as e:
        logger.warning(f"DB call fail ({getattr(fn, '__name__', '?')}): {e!r} — client reset karke dobara try")
        await db.reset_client()
        return await fn(*args)


async def _get_row_safe(token: str, cached: bool = True):
    """Bot ki row. DB poori tarah down ho tab bhi exception nahi uthata:
    purana cached row (ya None => default 👍) deta hai, taaki reaction na ruke."""
    try:
        return await _db_retry(_get_row_cached if cached else db.get_bot, token)
    except Exception as e:
        logger.error(f"Bot row load nahi hui ...{token[-6:]}: {e!r} — default reactions use honge")
        hit = _row_cache.get(token)
        return hit[1] if hit else None


def _spawn(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    return task


def _get_session() -> AiohttpSession:
    global _shared_session
    if _shared_session is None:
        _shared_session = AiohttpSession(limit=300)
    return _shared_session

JOINED_STATUSES = {"member", "administrator", "creator"}


def _build_admin_ids() -> set[int]:
    ids = set()
    for raw in [ADMIN_USER_ID, *ADMIN_USER_IDS]:
        try:
            if raw is not None:
                ids.add(int(raw))
        except (TypeError, ValueError):
            pass
    return ids


_ADMIN_IDS = _build_admin_ids()


def _parse_reaction_tokens(raw: str | None) -> list[str]:
    """Parse standard emoji and Telegram custom emoji IDs.

    Custom emoji syntax is `ce:<custom_emoji_id>`; the ID is copied from a
    Telegram custom emoji entity. Keeping the ID as a string avoids loss of
    precision and works with Telegram's ReactionTypeCustomEmoji.
    """
    tokens = []
    for item in (raw or "").replace("\n", ",").split(","):
        token = item.strip()
        if not token:
            continue
        if token.startswith("ce:"):
            custom_id = token[3:].strip()
            if custom_id.isdigit() and custom_id not in {"0"}:
                tokens.append(f"ce:{custom_id}")
            continue
        tokens.append(token)
    # Stable de-duplication, keeping the configured order.
    return list(dict.fromkeys(tokens))


def _get_reaction_list(row) -> list[str]:
    raw = row["reactions"] if row and row.get("reactions") else ""
    return _parse_reaction_tokens(raw) or ["👍"]


def _add_buttons_kb(bot_username: str) -> InlineKeyboardMarkup:
    channel_url = f"https://t.me/{bot_username}?startchannel&admin=post_messages+edit_messages"
    group_url = f"https://t.me/{bot_username}?startgroup&admin=pin_messages+delete_messages"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [IKB(text="📢 Add to Channel", url=channel_url)],
            [IKB(text="👥 Add to Group", url=group_url)],
        ]
    )


def _force_join_kb(channels: list[str]) -> InlineKeyboardMarkup:
    rows = []
    for ch in channels:
        clean = ch.lstrip("@")
        rows.append([IKB(text=f"📢 Join {ch}", url=f"https://t.me/{clean}")])
    rows.append([IKB(text="✅ I've Joined — Continue", callback_data="check_join")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _chat_reaction_config(token: str, message: Message, row) -> tuple[bool, list[str], bool]:
    """Register chat once and return enabled, reactions, smart-mode."""
    key = (token, int(message.chat.id))
    now = time.monotonic()
    cached_cfg = _chat_cfg_cache.get(key)
    if cached_cfg and now - cached_cfg[0] < _CHAT_CFG_TTL:
        cfg = cached_cfg[1]
    else:
        try:
            await _db_retry(db.register_worker_chat, token, message.chat.id, message.chat.title or message.chat.username or str(message.chat.id), message.chat.type)
            cfg = await _db_retry(db.get_worker_chat_settings, token, message.chat.id)
            _chat_cfg_cache[key] = (now, cfg)
        except Exception as e:
            logger.warning(f"Chat settings read failed: {e!r}")
            cfg = {"enabled": True, "smart_mode": False, "reactions": None}
    if not cfg.get("enabled", True):
        return False, [], False
    raw = cfg.get("reactions") or ""
    reactions = _parse_reaction_tokens(raw) if raw else _get_reaction_list(row)
    return True, reactions or ["👍"], bool(cfg.get("smart_mode", False))


def _smart_reactions(message: Message, fallback: list[str]) -> list[str]:
    """Lightweight keyword-based smart selection; falls back to configured set."""
    text = (message.text or message.caption or "").lower()
    rules = [
        (("congrat", "win", "winner", "🎉", "giveaway"), ["🎉", "🔥", "👏"]),
        (("news", "update", "announce", "breaking"), ["👀", "🔥", "👍"]),
        (("love", "thank", "thanks", "❤️"), ["❤️", "🥰", "👍"]),
        (("question", "help", "how to", "?"), ["🤔", "👍", "👀"]),
        (("sale", "offer", "discount", "launch"), ["🔥", "😍", "👍"]),
    ]
    for words, picks in rules:
        if any(w in text for w in words):
            allowed = [e for e in picks if e in fallback]
            if allowed:
                return allowed
    return fallback


_failure_streak: dict[tuple[str, int], int] = {}
_health_alert_last: dict[tuple[str, int], float] = {}


async def _record_event(bot: Bot, token: str, chat_id: int, success: bool, error: str = None):
    key = (token, int(chat_id))
    try:
        await db.record_worker_event(token, chat_id, success, error)
    except Exception as e:
        logger.debug(f"Analytics write skipped: {e!r}")
    if success:
        _failure_streak[key] = 0
        return
    _failure_streak[key] = _failure_streak.get(key, 0) + 1
    now = time.monotonic()
    # Notify owner after 3 consecutive failures, then at most once per 30 min.
    if _failure_streak[key] >= 3 and now - _health_alert_last.get(key, 0) >= 1800:
        try:
            row = await _get_row_safe(token)
            owner_id = int(row.get("owner_id")) if row and row.get("owner_id") else None
            if owner_id:
                safe_error = str(error or "Unknown Telegram API error")[:300].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                await bot.send_message(
                    owner_id,
                    "🚨 <b>Worker Health Alert</b>\n\n"
                    f"Your worker encountered {_failure_streak[key]} consecutive reaction failures.\n"
                    f"Chat ID: <code>{chat_id}</code>\n"
                    f"Latest error: <code>{safe_error}</code>\n\n"
                    "Check bot admin permissions and the chat's allowed reactions.",
                )
                _health_alert_last[key] = now
        except Exception as alert_error:
            logger.debug(f"Health alert delivery unavailable: {alert_error!r}")


async def _react_to_post(bot: Bot, chat_id: int, message_id: int, reactions: list[str], token: str = ""):
    """Apply one configured reaction and record success/failure analytics."""
    token = random.choice(reactions or ["👍"])
    for attempt in range(3):
        try:
            if token.startswith("ce:"):
                reaction_obj = ReactionTypeCustomEmoji(custom_emoji_id=token[3:])
            else:
                reaction_obj = ReactionTypeEmoji(emoji=token)
            await bot.set_message_reaction(
                chat_id=chat_id,
                message_id=message_id,
                reaction=[reaction_obj],
                is_big=False,
            )
            if token:
                await _record_event(bot, token, chat_id, True)
            return
        except TelegramRetryAfter as e:
            # Flood limit: Telegram jitna bole utna ruk ke dobara try
            if e.retry_after > 30:
                logger.warning(f"Flood wait {e.retry_after}s, skip chat={chat_id} msg={message_id}")
                if token:
                    await _record_event(bot, token, chat_id, False, f"Flood wait {e.retry_after}s")
                return
            await asyncio.sleep(e.retry_after + 0.5)
        except TelegramAPIError as e:
            if "REACTION_INVALID" in str(e).upper() and token != "👍":
                token = "👍"  # unsupported emoji/custom ID ho to safe fallback
                continue
            logger.warning(f"Failed to react on chat={chat_id} msg={message_id}: {e}")
            if token:
                await _record_event(bot, token, chat_id, False, str(e))
            return
        except Exception as e:
            logger.warning(f"Reaction network error chat={chat_id}: {e}")
            if attempt == 2 and token:
                await _record_event(bot, token, chat_id, False, str(e))
            await asyncio.sleep(1 + attempt)


async def _is_user_joined(bot: Bot, channel: str, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id=channel, user_id=user_id)
        return member.status in JOINED_STATUSES
    except TelegramAPIError as e:
        # Agar bot khud channel me admin nahi hai to check fail ho sakta hai
        logger.warning(f"Force-join check failed for {channel}: {e}")
        return False


async def _pending_channels(bot: Bot, token: str, user_id: int) -> list[str]:
    channels = await db.list_force_join_channels(token)
    pending = []
    for ch in channels:
        if not await _is_user_joined(bot, ch, user_id):
            pending.append(ch)
    return pending


async def _send_welcome(message: Message, bot: Bot, bot_username: str, token: str):
    row = await _get_row_safe(token, cached=False)
    template = (row["welcome_message"] if row and row["welcome_message"] else
                "✨ <b>Welcome to {bot_name}!</b> ✨")
    text = template.format(bot_name=f"@{bot_username}")
    await message.answer(text, reply_markup=_add_buttons_kb(bot_username))


async def _username_of(bot: Bot) -> str:
    info = running_workers.get(bot.token)
    if info and info.get("username"):
        return info["username"]
    me = await bot.me()
    if info is not None:
        info["username"] = me.username
    return me.username


def _build_dispatcher() -> Dispatcher:
    """Saare handlers. Bot instance aiogram khud `bot` argument me deta hai,
    isliye ek hi Dispatcher hazaaron bots ke liye reuse ho sakta hai."""
    dp = Dispatcher()

    access.register(dp)

    @dp.message(Command("start"))
    async def on_start(message: Message, bot: Bot):
        if not message.from_user or not await access.active(message.from_user.id):
            return await access.prompt(message)
        token = bot.token
        row = await _get_row_safe(token, cached=False)

        reactions = _get_reaction_list(row) if row else ["👍"]
        await _react_to_post(bot, message.chat.id, message.message_id, reactions, token=token)

        pending = await _pending_channels(bot, token, message.from_user.id)
        if pending:
            await message.answer(
                "🔒 <b>One Last Step</b>\n\n"
                "Please join the channels below to unlock this bot. "
                "Once you're done, tap <b>I've Joined</b> to continue:",
                reply_markup=_force_join_kb(pending),
            )
            return
        await _send_welcome(message, bot, await _username_of(bot), token)

    @dp.callback_query(F.data == "check_join")
    async def on_check_join(callback: CallbackQuery, bot: Bot):
        token = bot.token
        pending = await _pending_channels(bot, token, callback.from_user.id)
        if pending:
            await callback.answer("❌ You haven't joined all the required channels yet.", show_alert=True)
            return
        await callback.answer("✅ Verified successfully!")
        await callback.message.delete()
        await _send_welcome(callback.message, bot, await _username_of(bot), token)

    @dp.message(F.new_chat_members)
    async def on_added_to_chat(message: Message, bot: Bot):
        for member in message.new_chat_members:
            if member.id == bot.id:
                if not await access.owner_active(await _get_row_safe(bot.token)):
                    return await access.prompt(message)
                await message.answer(
                    "✅ <b>Successfully Added!</b>\n\n"
                    "Please promote me to <b>admin</b> so I can react to new "
                    "posts automatically. 🔥"
                )

    async def _handle_reactable(message: Message, bot: Bot):
        row = await _get_row_safe(bot.token)
        if not await access.owner_active(row):
            return
        enabled, reactions, smart = await _chat_reaction_config(bot.token, message, row)
        if not enabled:
            return
        if smart:
            reactions = _smart_reactions(message, reactions)
        await _react_to_post(bot, message.chat.id, message.message_id, reactions, token=bot.token)

    @dp.channel_post()
    async def on_channel_post(message: Message, bot: Bot):
        await _handle_reactable(message, bot)

    @dp.edited_channel_post()
    async def on_edited_channel_post(message: Message, bot: Bot):
        await _handle_reactable(message, bot)

    @dp.message(F.chat.type.in_({"group", "supergroup"}))
    async def on_group_message(message: Message, bot: Bot):
        await _handle_reactable(message, bot)

    @dp.edited_message(F.chat.type.in_({"group", "supergroup"}))
    async def on_edited_group_message(message: Message, bot: Bot):
        await _handle_reactable(message, bot)

    return dp


def _get_dp() -> Dispatcher:
    global _shared_dp
    if _shared_dp is None:
        _shared_dp = _build_dispatcher()
    return _shared_dp


# ====================== POLLING mode (fallback) ======================

_polling_session: AiohttpSession | None = None


def _get_polling_session() -> AiohttpSession:
    """Saare polling bots ke liye ek shared session (limit=0 => unlimited
    connections, warna 300+ bots ke long-poll ek doosre ko rok dete hain)."""
    global _polling_session
    if _polling_session is None:
        _polling_session = AiohttpSession(limit=0)
    return _polling_session


async def _run_single_worker(token: str, owner_id: int):
    """Auto-retry ke saath polling. Ek temporary error se bot kabhi permanently
    band nahi hota; sirf invalid/revoked token par ruk jata hai."""
    me_task = asyncio.current_task()
    backoff = 5
    # Har polling bot ka APNA Dispatcher: aiogram ek Dispatcher par
    # start_polling ek saath do baar nahi chalne deta (internal lock), isliye
    # shared dp par sirf pehla bot chalta aur baaki chup baithe rehte the
    # (jabki admin panel me 🟢 dikhta tha).
    own_dp = _build_dispatcher()
    try:
        while True:
            bot = Bot(token=token, session=_get_polling_session(),
                      default=DefaultBotProperties(parse_mode="HTML"))
            try:
                me = await bot.get_me()
                info = running_workers.get(token)
                if info is None or info.get("task") is not me_task:
                    return  # stop/restart ho chuka
                info.update({"bot": bot, "dp": own_dp, "username": me.username,
                             "mode": "polling", "polling_ok": True})
                try:
                    await bot.delete_webhook(drop_pending_updates=False)
                except Exception as e:
                    logger.warning(f"delete_webhook fail @{me.username}: {e}")
                backoff = 5
                await own_dp.start_polling(bot, handle_signals=False, close_bot_session=False)
                return
            except asyncio.CancelledError:
                raise
            except TelegramUnauthorizedError:
                logger.warning(f"Token invalid/revoked, worker skip: ...{token[-6:]}")
                return
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except Exception as e:
                logger.warning(f"Polling worker error ...{token[-6:]}: {e!r} — retry in {backoff}s")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 120)
    finally:
        info = running_workers.get(token)
        if info is not None and info.get("task") is me_task:
            running_workers.pop(token, None)


# ====================== WEBHOOK mode ======================

def _register_webhook_worker(token: str, username: str | None) -> Bot:
    """Sirf memory me register karta hai (network call nahi) — taaki
    Telegram ke purane pending updates ke liye handler turant ready ho."""
    bot = Bot(
        token=token,
        session=_get_session(),
        default=DefaultBotProperties(parse_mode="HTML"),
    )
    running_workers[token] = {
        "task": None,
        "bot": bot,
        "dp": _get_dp(),
        "username": username or None,
        "mode": "webhook",
        "webhook_ok": False,
    }
    _path_to_token[_path_id(token)] = token
    return bot


def _unregister_webhook_worker(token: str):
    running_workers.pop(token, None)
    _path_to_token.pop(_path_id(token), None)
    _row_cache.pop(token, None)


def _webhook_url(token: str) -> str:
    return f"{_BASE_URL}/wh/{_path_id(token)}"


async def _set_webhook(token: str) -> str:
    """Return: "ok" | "unauthorized" | "failed"."""
    info = running_workers.get(token)
    bot = info.get("bot") if info else None
    if bot is None:
        return "failed"
    url = _webhook_url(token)
    for attempt in range(3):
        try:
            await bot.set_webhook(
                url=url,
                secret_token=_header_secret(token),
                allowed_updates=_WEBHOOK_ALLOWED_UPDATES,
                drop_pending_updates=False,
                max_connections=40,
            )
            info["webhook_ok"] = True
            return "ok"
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except TelegramUnauthorizedError:
            return "unauthorized"
        except Exception as e:
            logger.warning(f"set_webhook fail (try {attempt + 1}/3) token=...{token[-6:]}: {e}")
            await asyncio.sleep(2 * (attempt + 1))
    return "failed"


async def _retry_webhook_later(token: str):
    """Jab tak webhook set na ho jaye tab tak retry (backoff max 5 min)."""
    delay = 30
    while True:
        await asyncio.sleep(delay)
        info = running_workers.get(token)
        if info is None:
            return
        if info.get("webhook_ok"):
            return
        res = await _set_webhook(token)
        if res == "ok":
            logger.info(f"Webhook retry successful for token=...{token[-6:]}")
            return
        if res == "unauthorized":
            _unregister_webhook_worker(token)
            return
        delay = min(delay * 2, 300)


async def _activate_webhook(token: str) -> str:
    res = await _set_webhook(token)
    if res == "unauthorized":
        logger.warning(f"Token invalid/revoked, worker skip (DB me safe hai): ...{token[-6:]}")
        _unregister_webhook_worker(token)
    elif res == "failed":
        _spawn(_retry_webhook_later(token))
    return res


async def _process_update(bot: Bot, update: Update):
    async with _update_sem:
        try:
            await _get_dp().feed_update(bot, update)
        except Exception:
            logger.exception("Update process karte waqt error")


async def webhook_handler(request: web.Request) -> web.Response:
    token = _path_to_token.get(request.match_info.get("path_id", ""))
    if token is None:
        # Abhi start ho raha hai -> 503 (Telegram baad me retry karega);
        # warna ye bot ab exist nahi karta -> 404.
        return web.Response(status=503 if not _loaded else 404)

    given = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(given, _header_secret(token)):
        return web.Response(status=403)

    info = running_workers.get(token)
    bot = info.get("bot") if info else None
    if bot is None:
        return web.Response(status=503)

    try:
        update = Update.model_validate(await request.json(), context={"bot": bot})
    except Exception:
        return web.Response(status=400)

    _spawn(_process_update(bot, update))
    return web.Response(text="ok")


def register_routes(app: web.Application):
    app.router.add_post("/wh/{path_id}", webhook_handler)


# ====================== Public API (main.py use karta hai) ======================

async def start_worker(token: str, owner_id: int, username: str | None = None):
    if token in running_workers:
        return

    if not webhook_enabled():
        running_workers[token] = {"task": None, "bot": None, "dp": None, "username": None,
                                  "mode": "polling", "polling_ok": False}
        task = asyncio.create_task(_run_single_worker(token, owner_id))
        running_workers[token]["task"] = task
        return

    try:
        if not username:
            row = await db.get_bot(token)
            username = row["bot_username"] if row else None
        _register_webhook_worker(token, username)
    except Exception as e:
        logger.warning(f"Worker register fail token=...{token[-6:]}: {e}")
        _unregister_webhook_worker(token)
        return
    await _activate_webhook(token)


async def stop_worker(token: str, delete_webhook: bool = True):
    info = running_workers.get(token)
    if not info:
        return

    if info.get("mode") == "webhook":
        bot = info.get("bot")
        _unregister_webhook_worker(token)
        if delete_webhook and bot is not None:
            try:
                await bot.delete_webhook(drop_pending_updates=False)
            except Exception as e:
                logger.warning(f"delete_webhook fail on stop: {e}")
        return

    task = info.get("task")
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    running_workers.pop(token, None)


async def restart_worker(token: str, owner_id: int):
    await stop_worker(token, delete_webhook=False)
    await start_worker(token, owner_id)


async def restart_all(rows, parallel: int = 15, progress_cb=None) -> int:
    """Saare workers parallel me restart (1000 bots sequentially bahut slow tha)."""
    sem = asyncio.Semaphore(parallel)
    done = 0

    async def one(row):
        nonlocal done
        async with sem:
            try:
                await restart_worker(row["token"], row["owner_id"])
            except Exception:
                logger.exception("restart fail")
            done += 1
            if progress_cb and done % 50 == 0:
                try:
                    await progress_cb(done)
                except Exception:
                    pass

    await asyncio.gather(*(one(r) for r in rows))
    return done


async def keepalive_loop(interval: int = 600):
    """Render free plan 15 min idle par so jata hai — khud ko ping karte raho."""
    if not _BASE_URL.startswith("https://"):
        return
    import aiohttp
    while True:
        await asyncio.sleep(interval)
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
                await s.get(_BASE_URL + "/")
        except Exception:
            pass


async def _load_active_bots_forever() -> list:
    """Startup par DB temporary down/slow ho (Supabase wake-up, network blip)
    to pehle poora startup chup-chaap fail ho jata tha aur KOI worker register
    nahi hota tha — ab tab tak retry karta hai jab tak list mil na jaye."""
    delay = 5
    while True:
        try:
            return await db.get_all_active_bots()
        except Exception as e:
            logger.error(f"Saved workers DB se load nahi hue: {e!r} — {delay}s me dobara try")
            await db.reset_client()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)


async def start_all_saved_workers():
    global _loaded
    try:
        rows = await _load_active_bots_forever()

        if not webhook_enabled():
            logger.info("Worker mode: POLLING")
            logger.warning("POLLING mode me 1000+ bots free hosting par bhaari padte hain — "
                           "https URL (WEBHOOK_BASE_URL) set karke WEBHOOK mode use karein.")
            for n, row in enumerate(rows):
                await start_worker(row["token"], row["owner_id"])
                if n % 10 == 9:
                    await asyncio.sleep(1)  # ek saath sab get_me/delete_webhook na ho
            logger.info(f"Polling workers started: {len(rows)}")
            return

        logger.info(f"Worker mode: WEBHOOK ({_BASE_URL}) — {len(rows)} saved bots")
        pending = []
        for row in rows:
            token = row["token"]
            if token in running_workers:
                continue
            try:
                _register_webhook_worker(token, row.get("bot_username"))
                pending.append(row)
            except Exception as e:
                logger.warning(f"Worker register fail @{row.get('bot_username')}: {e}")
        _loaded = True

        sem = asyncio.Semaphore(_ACTIVATE_PARALLEL)
        live = 0

        async def activate(row):
            nonlocal live
            async with sem:
                res = await _activate_webhook(row["token"])
            if res == "ok":
                live += 1
                logger.info(f"Resumed worker: @{row.get('bot_username')}")

        await asyncio.gather(*(activate(r) for r in pending))
        logger.info(f"Webhook mode ready: {live}/{len(pending)} workers live")
    except Exception:
        logger.exception("start_all_saved_workers crash hua — 🔄 Restart All Workers try karo")
    finally:
        _loaded = True
