"""Premium access shared by the main bots and their workers."""
import asyncio
import html
import logging
import time
from datetime import datetime, timezone

from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter, TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup, InputMediaPhoto

import db
import premium
import supporters
import upi_qr
from config import DEFAULT_SUPPORT_USERNAME
from ui import IKB

log = logging.getLogger(__name__)
ADMINS = set()
issuer_name = None
# All manager and worker dispatchers run in one process. Only an explicit,
# persisted "off" opens access. Do not query Supabase on every channel post.
premium_required = True
FREE_ACCESS = "✅ Free access is active. No payment is required. Send /start to continue."
DEFAULT_NOTICE = (
    "Thank you for using Reaction Bot Pro. Every reaction takes just a moment, "
    "but keeping your bots online around the clock comes with ongoing hosting costs.\n\n"
    "Your payment helps cover those costs and keeps the service running. "
    "We’re grateful for your support."
)
DEFAULT_THANKS = "💛 Thank you for supporting Reaction Bot Pro!"
_owner_cache = {}
DEFAULT_BUTTON = "Get Access"
GENERATING = "<i>Generating QR…</i>"
# Inline keyboard labels have no parse mode. Only style the visible letters.
_ITALIC = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
    "𝐴𝐵𝐶𝐷𝐸𝐹𝐺𝐻𝐼𝐽𝐾𝐿𝑀𝑁𝑂𝑃𝑄𝑅𝑆𝑇𝑈𝑉𝑊𝑋𝑌𝑍𝑎𝑏𝑐𝑑𝑒𝑓𝑔ℎ𝑖𝑗𝑘𝑙𝑚𝑛𝑜𝑝𝑞𝑟𝑠𝑡𝑢𝑣𝑤𝑥𝑦𝑧",
)


def button_text(config):
    return (config.get("button") or DEFAULT_BUTTON).translate(_ITALIC)


def notice(config):
    body = html.escape(config["notice"] or DEFAULT_NOTICE)
    duration = premium.term_label(config["term"])
    prices = " or ".join(f"{amount} {currency}" for amount, currency in premium.plans(config).values())
    offer = f"{duration} · {prices}" if prices else duration
    return (
        f"💎 <b><i>Premium access required</i></b>\n\n<i>{body}</i>\n\n"
        f"<b><i>{offer}</i></b>\n"
        "<i>One payment covers your Telegram account across the main bot and all worker bots. "
        "Automatic reactions are paused until the worker owner activates Premium.</i>\n\n"
        "<i>Check your status with /premium or get help with /paysupport.</i>"
    )


def active_text(order):
    if order.get("expires_at"):
        end = datetime.fromisoformat(order["expires_at"].replace("Z", "+00:00")).astimezone(timezone.utc)
        return f"💎 <i>Premium is active until <b>{end:%d %b %Y, %H:%M UTC}</b>. Send /start to continue.</i>"
    return "💎 <i>Lifetime Premium is active. Send /start to continue.</i>"


def receipt(config, order):
    thanks = html.escape(config["thanks"] or DEFAULT_THANKS)
    return f"<b><i>{thanks}</i></b>\n\n<i>Your payment is confirmed.</i>\n{active_text(order)}"


async def initialize(username):
    """Check the schema before starting workers or announcing Premium."""
    global issuer_name, premium_required
    issuer_name = username
    sb = await db.get_client()
    await premium.check_schema(sb)
    await sb.table("premium_notices").select("user_id").limit(1).execute()
    premium_required = await db.get_setting("premium_required", "on") != "off"
    _owner_cache.clear()


async def set_requirement(required: bool):
    """Publish the change only after the database has accepted it."""
    global premium_required
    await db.set_setting("premium_required", "on" if required else "off")
    premium_required = required
    _owner_cache.clear()


async def active(uid, *, owner=False):
    if uid in ADMINS or not premium_required:
        return True
    order = await premium.current(uid)
    allowed = bool(order and order["status"] == "paid")
    if owner:
        ttl = 30
        if allowed and order.get("expires_at"):
            end = datetime.fromisoformat(order["expires_at"].replace("Z", "+00:00"))
            ttl = min(ttl, (end - datetime.now(timezone.utc)).total_seconds())
        _owner_cache[uid] = (time.monotonic() + ttl, allowed)
    return allowed


async def owner_active(row):
    if not row or not row.get("owner_id"):
        return False
    if not premium_required:
        return True
    uid = int(row["owner_id"])
    expires, allowed = _owner_cache.get(uid, (0, False))
    if expires <= time.monotonic():
        return await active(uid, owner=True)
    return allowed


def payment_options(config):
    rows = []
    for name, (amount, currency) in premium.plans(config).items():
        label = "UPI QR" if name == "Razorpay" else name
        rows.append([IKB(text=f"{label} · {amount} {currency}".translate(_ITALIC),
                         callback_data=f"pay:{name}:{amount}:{config['term']}")])
    return rows


def keyboard(config, direct=False):
    options = payment_options(config)
    if not options:
        return None
    if direct:
        action = options[0][0].callback_data if len(options) == 1 else "pay:methods"
        button = IKB(text=button_text(config), callback_data=action, style="success")
    else:
        button = IKB(text=button_text(config), url=f"https://t.me/{issuer_name}?start=premium", style="success")
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


async def prompt(message, *, main=False):
    if not premium_required:
        return await message.answer(FREE_ACCESS)
    config = await premium.settings()
    markup = keyboard(config, direct=main and message.chat.type == "private")
    text = notice(config)
    if not markup:
        text += "\n\n<i>Payments are currently unavailable. Please try again later.</i>"
    await message.answer(text, reply_markup=markup)


async def support(message):
    contact = await db.get_setting("support_username", DEFAULT_SUPPORT_USERNAME)
    await message.answer(f"<i>For payment assistance, contact {html.escape(contact)}</i>")


async def status(message, main_dispatcher):
    if message.from_user.id in ADMINS:
        return await message.answer("Admin access is active. Send /admin to manage Premium.")
    if not premium_required:
        return await message.answer(FREE_ACCESS)
    order = await premium.current(message.from_user.id)
    if order and order["status"] == "paid":
        return await message.answer(active_text(order))
    if order and main_dispatcher and message.chat.type == "private":
        return await send_order(message, order, await premium.settings())
    await prompt(message, main=main_dispatcher)


async def send_order(message, order, config, progress=None):
    if not premium_required:
        send = progress.edit_text if progress is not None else message.answer
        return await send(FREE_ACCESS)
    razor = order["provider"] == "Razorpay"
    rows = [[IKB(text="Check payment".translate(_ITALIC), callback_data="pay:check")]]
    if not razor:
        rows.insert(0, [IKB(text=button_text(config), url=order["url"], style="success")])
    markup = InlineKeyboardMarkup(inline_keyboard=rows)
    instruction = "Scan this QR with your UPI app." if razor else "Open Binance Pay to complete your payment."
    duration = premium.term_label(order.get("access_term", "lifetime"))
    text = (f"<b><i>Premium · {duration} · {order['amount']} {order['currency']}</i></b>\n\n<i>{instruction}\n"
            "This order is valid for 30 minutes from creation. We verify payments automatically. "
            "If you’ve already paid, please wait for confirmation and avoid paying twice.</i>")
    if not razor:
        return await message.answer(text, reply_markup=markup)

    if progress is None:
        progress = await message.answer(GENERATING)
    try:
        image = await upi_qr.render(order)
        if not premium_required:
            return await progress.edit_text(FREE_ACCESS)
        media = InputMediaPhoto(media=BufferedInputFile(image, filename="upi.png"),
                                caption=text, parse_mode="HTML")
        await progress.edit_media(media=media, reply_markup=markup)
    except Exception as exc:
        log.warning("UPI QR display failed for %s (%s)", order["reference"], type(exc).__name__)
        await progress.edit_text(
            "<i>We couldn’t display your QR. Use /premium to retry the same order or /paysupport for help. "
            "If you’ve already paid, check your payment below.</i>", reply_markup=markup)


async def _send_receipt(bot, order):
    config = await premium.settings()
    await bot.send_message(order["user_id"], receipt(config, order))


async def reconcile(order, bot):
    status = await premium.settle(order)
    if status == "paid":
        _owner_cache.pop(order["user_id"], None)
        # Only the successful pending → paid transition sends notifications.
        # A blocked chat must not prevent delivery to the other recipients.
        results = await asyncio.gather(_send_receipt(bot, order), supporters.notify(bot, order, ADMINS),
                                       return_exceptions=True)
        for recipient, result in zip(("buyer", "admins"), results):
            if isinstance(result, Exception):
                log.warning("Premium notification failed for %s (%s)", recipient, type(result).__name__)
    return status


async def payment_callback(callback, bot):
    uid = callback.from_user.id
    message = callback.message
    if message.chat.type != "private" or message.chat.id != uid:
        return await callback.answer("Open /premium in a private chat.", show_alert=True)
    if await db.is_banned(uid):
        return await callback.answer("Access suspended.", show_alert=True)
    checking = callback.data == "pay:check"
    choosing = callback.data == "pay:methods"
    # Previously issued orders may already be paid. Allow verification only.
    if not premium_required and not checking:
        return await callback.answer(FREE_ACCESS, show_alert=True)
    if not checking:
        config = await premium.settings()
    if not checking and not choosing:
        provider, _, quote = callback.data[4:].partition(":")
        shown, _, term = quote.partition(":")
        plan = premium.plans(config).get(provider)
        # Buttons sent before terms were added always advertised lifetime access.
        if not plan or shown != plan[0] or (term or "lifetime") != config["term"]:
            return await callback.answer("Open /premium to see current payment options.", show_alert=True)
    await callback.answer()
    progress = None
    try:
        order = await premium.current(uid)
        if uid in ADMINS:
            return await message.answer("Admin access is active.")
        if order and order["status"] == "paid":
            return await message.answer(active_text(order))
        if checking:
            if not order and not premium_required:
                return await message.answer(FREE_ACCESS)
            if not order:
                return await message.answer("<i>No pending order. Open /premium to get started.</i>")
            result = await reconcile(order, bot)
            if result == "pending":
                return await message.answer("<i>Payment is pending. We’ll continue checking automatically.</i>")
            if result == "closed" and not premium_required:
                return await message.answer(FREE_ACCESS)
            if result == "closed":
                return await message.answer("<i>This order has expired. Open /premium for a new order.</i>")
            if result == "unchanged":
                return await message.answer("<i>Your order has been updated. Check /premium for your status.</i>")
            return
        if not premium_required:
            return await message.answer(FREE_ACCESS)
        if choosing:
            if order:
                return await send_order(message, order, config)
            options = payment_options(config)
            if not options:
                return await message.answer("<i>Payments are currently unavailable. Try /premium later.</i>")
            duration = premium.term_label(config["term"])
            return await message.answer(
                f"<i>Choose a payment method for <b>{duration}</b> access.</i>",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=options))
        if not order:
            if provider == "Razorpay":
                progress = await message.answer(GENERATING)
            # /premium can be used without /start. Save the payer’s Telegram profile too.
            try:
                await db.add_user(uid, username=callback.from_user.username, first_name=callback.from_user.first_name)
            except Exception as exc:
                log.warning("Payer profile update failed (%s)", type(exc).__name__)
            if not premium_required:
                send = progress.edit_text if progress is not None else message.answer
                return await send(FREE_ACCESS)
            order = await premium.create(uid, bot.id, provider, *plan, config["term"])
        elif (order["provider"] != provider or order.get("access_term", "lifetime") != config["term"]
              or premium.price(str(order["amount"])) != plan[0]):
            return await message.answer(
                "<i>Your pending order keeps its original price and duration. Open /premium to view it "
                "or wait for it to expire before choosing a new one.</i>")
        await send_order(message, order, config, progress)
    except Exception as exc:
        log.warning("Premium checkout unavailable (%s)", type(exc).__name__)
        send = progress.edit_text if progress is not None else message.answer
        await send("<i>We couldn’t confirm your order. If you’ve paid, please do not pay again. "
                   "Check /premium or contact /paysupport.</i>")


async def message_gate(handler, message, data):
    # Public commands register the user, show payment help, or check access themselves.
    if data["handler"].flags.get("premium_public"):
        return await handler(message, data)
    if not message.from_user:
        return
    if not await active(message.from_user.id):
        return await prompt(message, main=True)
    return await handler(message, data)


async def callback_gate(handler, callback, data):
    if not callback.message:
        return await callback.answer("Open /premium in a private chat.", show_alert=True)
    main = data.get("main_dispatcher", False)
    if main and (callback.data or "").startswith("pay:"):
        return await payment_callback(callback, data["bot"])
    if not await active(callback.from_user.id):
        await callback.answer()
        return await prompt(callback.message, main=main)
    return await handler(callback, data)


def register(dp, *, main=False):
    dp["main_dispatcher"] = main
    dp.message.register(support, Command("paysupport"), flags={"premium_public": True})
    dp.message.register(status, Command("premium"), flags={"premium_public": True})
    if main:
        dp.message.middleware(message_gate)
    dp.callback_query.outer_middleware(callback_gate)


async def monitor(*clients):
    """Resume pending orders on restart. Reconcile in small batches to bound API traffic."""
    bots = {bot.id: bot for bot in clients}

    async def check(order):
        try:
            await reconcile(order, bots[order["bot_id"]])
        except Exception as exc:
            log.warning("Payment verification failed for %s (%s)", order["reference"], type(exc).__name__)

    while True:
        try:
            rows = await premium.pending_orders(list(bots))
            for start in range(0, len(rows), 5):
                await asyncio.gather(*(check(order) for order in rows[start:start + 5]))
        except Exception as exc:
            log.warning("Payment queue unavailable (%s)", type(exc).__name__)
        await asyncio.sleep(30)


async def notify_existing(*bots):
    """One notice per reachable unpaid account across restarts and main bots."""
    if not premium_required:
        return
    config = await premium.settings()
    text = notice(config)
    markup = keyboard(config, direct=True)
    if not markup:
        log.warning("No payment providers configured. Skipping Premium notices.")
        return
    try:
        sb = await db.get_client()
        for uid in await db.get_all_user_ids():
            if not premium_required:
                return
            if uid in ADMINS:
                continue
            try:
                sent = await sb.table("premium_notices").select("user_id").eq("user_id", uid).execute()
                if sent.data or await active(uid):
                    continue
                for bot in bots:
                    try:
                        await asyncio.sleep(0.08)
                        if not premium_required:
                            return
                        await bot.send_message(uid, text, reply_markup=markup)
                    except TelegramRetryAfter as exc:
                        await asyncio.sleep(exc.retry_after + 1)
                        if not premium_required:
                            return
                        await bot.send_message(uid, text, reply_markup=markup)
                    except (TelegramForbiddenError, TelegramBadRequest):
                        continue
                    await sb.table("premium_notices").upsert({"user_id": uid}).execute()
                    break
            except Exception:
                log.exception("Premium notice failed for %s", uid)
    except Exception:
        log.exception("Premium notices unavailable")
