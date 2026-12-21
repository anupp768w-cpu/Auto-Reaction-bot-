"""Private admin payment alerts and a directory of verified Premium buyers."""
import asyncio
import html
import logging
from collections import Counter
from datetime import datetime, timezone

from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup

import db
import premium
from ui import IKB

log = logging.getLogger(__name__)
PAGE_SIZE = 8


def directory_button():
    return IKB(text="💛 Premium Supporters", callback_data="adm:supporters")


def _profile(uid, user):
    user = user or {}
    name = " ".join((user.get("first_name") or "").split())[:64]
    username = (user.get("username") or "")[:32]
    label = html.escape(name or ("@" + username if username else "Telegram user"))
    link = f'<a href="tg://user?id={int(uid)}">{label}</a>'
    if name and username:
        link += f" @{html.escape(username)}"
    return f"{link} · <code>{int(uid)}</code>"


def _utc(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _payment(order):
    amount = premium.price(str(order["amount"]))
    term = premium.term_label(order.get("access_term", "lifetime"))
    return f"{amount} {order['currency']} · {order['provider']} · {term}"


def _active(order, now):
    return order["status"] == "paid" and (
        not order.get("expires_at") or _utc(order["expires_at"]) > now
    )


def _validity(order, now):
    end = order.get("expires_at")
    if end and _utc(end) <= now:
        return f"Expired {_utc(end):%d %b %Y}"
    if order["status"] != "paid":
        return "Closed"
    return f"Active until {_utc(end):%d %b %Y, %H:%M UTC}" if end else "Active · Lifetime"


def _alert_key(admin_id):
    return f"premium_payment_alerts_{admin_id}"


async def alerts_enabled(admin_id):
    return await db.get_setting(_alert_key(admin_id), "on") != "off"


async def _send_alert(bot, admin_id, text):
    try:
        if not await alerts_enabled(admin_id):
            return
        markup = InlineKeyboardMarkup(inline_keyboard=[[directory_button()]])
        try:
            await bot.send_message(admin_id, text, reply_markup=markup, protect_content=True)
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after + 1)
            await bot.send_message(admin_id, text, reply_markup=markup, protect_content=True)
    except Exception as exc:
        log.warning("Premium alert delivery failed for admin %s (%s)", admin_id, type(exc).__name__)


async def notify(bot, order, admins):
    recipients = [uid for uid in admins if uid > 0]
    if not recipients:
        return
    uid = order["user_id"]
    try:
        user = await db.get_user(uid)
    except Exception as exc:
        log.warning("Supporter profile unavailable (%s)", type(exc).__name__)
        user = None
    now = datetime.now(timezone.utc)
    paid = _utc(order["paid_at"]) if order.get("paid_at") else now
    text = (
        "💎 <b><i>Payment verified · Premium activated</i></b>\n\n"
        f"{_profile(uid, user)}\n"
        f"<b>{_payment(order)}</b>\n"
        f"Verified {paid:%d %b %Y, %H:%M UTC}\n"
        f"{_validity(order, now)}\n\n"
        "💛 <i>This supporter helped keep Reaction Bot Pro online.</i>"
    )
    await asyncio.gather(*(_send_alert(bot, admin_id, text) for admin_id in recipients))


async def _purchases(sb):
    # Expired purchases become closed. A paid_at timestamp distinguishes them
    # from unpaid checkouts that were cancelled or timed out.
    fields = "user_id,amount,currency,provider,status,created_at"
    if not premium.legacy_schema:
        fields += ",access_term,expires_at,paid_at"

    def query():
        q = sb.table(premium.TABLE).select(fields)
        if premium.legacy_schema:
            q = q.eq("status", "paid")
        else:
            q = q.or_("status.eq.paid,and(status.eq.closed,paid_at.not.is.null)")
        return q.order("created_at", desc=True).order("reference")

    return await db._fetch_all(query)


async def page(admin_id, view, number):
    sb = await db.get_client()
    orders = await _purchases(sb)
    now = datetime.now(timezone.utc)
    counts = Counter()
    latest = {}
    for order in orders:
        uid = order["user_id"]
        counts[uid] += 1
        latest.setdefault(uid, order)
    active = [o for o in latest.values() if _active(o, now)]
    rows = active if view == "active" else list(latest.values())
    pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
    number = min(number, pages - 1)
    offset = number * PAGE_SIZE
    batch = rows[offset:offset + PAGE_SIZE]
    users = {}
    if batch:
        result = (await sb.table("users").select("user_id,first_name,username")
                  .in_("user_id", [o["user_id"] for o in batch]).execute())
        users = {u["user_id"]: u for u in result.data}

    text = [
        "💛 <b><i>Premium Supporters</i></b>",
        "<i>Thank you to everyone helping keep Reaction Bot Pro online.</i>\n",
        f"<b>{len(latest)}</b> supporters · <b>{len(active)}</b> active · <b>{len(orders)}</b> payments",
        f"{'Active only' if view == 'active' else 'All supporters'} · Page {number + 1}/{pages}",
    ]
    for i, order in enumerate(batch, offset + 1):
        uid = order["user_id"]
        repeats = f" · {counts[uid]} payments" if counts[uid] > 1 else ""
        text.extend([f"\n{i}. {_profile(uid, users.get(uid))}",
                     f"{_payment(order)}{repeats}", _validity(order, now)])
    if not batch:
        text.append("\nNo active supporters." if view == "active" else "\nNo verified payments yet.")

    enabled = await alerts_enabled(admin_id)
    buttons = []
    nav = []
    if number:
        nav.append(IKB(text="← Previous", callback_data=f"adm:supporters:{view}:{number - 1}"))
    if number + 1 < pages:
        nav.append(IKB(text="Next →", callback_data=f"adm:supporters:{view}:{number + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([IKB(text="Show all supporters", callback_data="adm:supporters:all:0") if view == "active"
                    else IKB(text="Show active only", callback_data="adm:supporters:active:0")])
    buttons.append([IKB(text="🔔 My payment alerts · On" if enabled else "🔕 My payment alerts · Off",
                        callback_data=f"adm:supporters:{view}:{number}:{'off' if enabled else 'on'}")])
    buttons.append([IKB(text="Close", callback_data="adm:supporters:close")])
    return "\n".join(text), InlineKeyboardMarkup(inline_keyboard=buttons)


async def handle(callback, admins):
    uid = callback.from_user.id
    message = callback.message
    if uid not in admins or not message or message.chat.type != "private" or message.chat.id != uid:
        return await callback.answer("Only available in an administrator’s private chat.", show_alert=True)
    parts = callback.data.split(":")[2:]
    if parts == ["close"]:
        await callback.answer()
        return await message.delete()
    view, number = "all", 0
    if parts:
        if (len(parts) not in (2, 3) or parts[0] not in ("active", "all")
                or not parts[1].isdecimal() or (len(parts) == 3 and parts[2] not in ("on", "off"))):
            return await callback.answer("Reopen Premium Supporters.")
        view, number = parts[0], int(parts[1])
    if len(parts) == 3:
        await db.set_setting(_alert_key(uid), parts[2])
        await callback.answer(f"Your payment alerts are {parts[2]}.")
    else:
        await callback.answer()
    text, markup = await page(uid, view, number)
    if not parts:
        # Leave the original receipt or settings draft intact.
        return await message.answer(text, reply_markup=markup, protect_content=True)
    return await message.edit_text(text, reply_markup=markup)
