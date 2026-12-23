"""Merchant API clients and persistent Premium orders."""
import asyncio
import base64
import calendar
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlparse

import aiohttp
from postgrest.exceptions import APIError

import db

log = logging.getLogger(__name__)
TABLE = "premium_orders"
RAZOR = "https://api.razorpay.com/v1/payments/qr_codes"
BINANCE = "https://bpay.binanceapi.com/binancepay/openapi"
TTL = 30 * 60
legacy_schema = False


# One live offer. Each checkout snapshots its own amount, currency and term.
PROVIDERS = {
    "Razorpay": ("inr", "INR", "RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET"),
    "Binance Pay": ("usdt", "USDT", "BINANCE_PAY_CERT_SN", "BINANCE_PAY_SECRET"),
}
UNITS = {"h": "hour", "d": "day", "w": "week", "m": "month", "y": "year"}
LIMITS = {"h": 876000, "d": 36500, "w": 5200, "m": 1200, "y": 100}


def price(raw):
    value = raw.strip()
    if not re.fullmatch(r"[0-9]{1,10}(?:[.][0-9]{1,2})?", value) or Decimal(value) <= 0:
        raise ValueError("Enter a positive amount with up to two decimal places.")
    return f"{Decimal(value):.2f}"


def parse_term(raw):
    text = raw.strip().lower()
    if text == "lifetime":
        return text
    match = re.fullmatch(r"([1-9][0-9]{0,5})\s*(h|hours?|d|days?|w|weeks?|m|months?|y|years?)", text)
    if not match:
        raise ValueError("Enter a duration such as 15 days, 1 month, 2 years or Lifetime.")
    count, unit = int(match[1]), match[2][0]
    if count > LIMITS[unit]:
        raise ValueError("Choose a shorter duration or select Lifetime.")
    return f"{count}{unit}"


def term_label(term):
    if term == "lifetime":
        return "Lifetime"
    n = int(term[:-1])
    return f"{n} {UNITS[term[-1]]}" + ("" if n == 1 else "s")


def expiry(start, term):
    if term == "lifetime":
        return None
    count, unit = int(term[:-1]), term[-1]
    if unit in ("m", "y"):
        # Clamp to the last valid date, including leap years.
        months = count if unit == "m" else count * 12
        year, month = divmod(start.year * 12 + start.month - 1 + months, 12)
        day = min(start.day, calendar.monthrange(year, month + 1)[1])
        return start.replace(year=year, month=month + 1, day=day)
    return start + timedelta(**{UNITS[unit] + "s": count})


def defaults():
    return {"inr": os.getenv("PREMIUM_INR", "49"), "usdt": os.getenv("PREMIUM_USDT", "1"),
            "term": "lifetime", "inr_enabled": "on", "usdt_enabled": "on",
            "notice": "", "thanks": "", "button": ""}


async def check_schema(sb):
    """Keep existing lifetime checkouts running during a rolling database upgrade."""
    global legacy_schema
    try:
        await sb.table(TABLE).select("access_term,paid_at,expires_at").limit(1).execute()
    except APIError as exc:
        if exc.code not in ("42703", "PGRST204") or "access_term" not in exc.message:
            raise
        legacy_schema = True
        log.warning("Premium editor disabled. Apply the Premium plan editor SQL and restart.")
        return
    legacy_schema = False
    await settings()


async def settings():
    if legacy_schema:
        return defaults()
    sb = await db.get_client()
    # Display labels use the existing global UI settings. Pricing remains service-role only.
    result, label = await asyncio.gather(
        sb.table("premium_settings").select("key,value").execute(),
        db.get_setting("premium_button_text", ""),
    )
    config = defaults()
    config.update({row["key"]: row["value"] for row in result.data if row["key"] in config})
    config["button"] = label
    return config


async def save_settings(changes):
    if "button" in changes:
        await db.set_setting("premium_button_text", changes["button"])
    rows = [{"key": key, "value": value} for key, value in changes.items() if key != "button"]
    if rows:
        sb = await db.get_client()
        await sb.table("premium_settings").upsert(rows, on_conflict="key").execute()


def plans(config=None):
    config = config or defaults()
    options = {}
    for name, (key, currency, merchant, secret) in PROVIDERS.items():
        if config[key + "_enabled"] == "on" and os.getenv(merchant) and os.getenv(secret):
            try:
                options[name] = (price(config[key]), currency)
            except ValueError:
                log.error("Invalid %s price, disabling %s", currency, name)
    return options


async def request(method, url, **kwargs):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as client:
        async with client.request(method, url, allow_redirects=False, **kwargs) as response:
            response.raise_for_status()
            if response.status not in (200, 201):
                raise ValueError("Unexpected payment API response")
            return await response.json()


async def binance(path, payload):
    body = json.dumps(payload, separators=(",", ":"))
    stamp = str(int(time.time() * 1000))
    nonce = secrets.token_hex(16)
    signed = f"{stamp}\n{nonce}\n{body}\n".encode()
    signature = hmac.new(os.environ["BINANCE_PAY_SECRET"].encode(), signed, hashlib.sha512)
    result = await request("POST", BINANCE + path, data=body.encode(), headers={
        "Content-Type": "application/json",
        "BinancePay-Timestamp": stamp,
        "BinancePay-Nonce": nonce,
        "BinancePay-Certificate-SN": os.environ["BINANCE_PAY_CERT_SN"],
        "BinancePay-Signature": signature.hexdigest().upper(),
    })
    if result["status"] != "SUCCESS" or result["code"] != "000000":
        raise ValueError("Binance Pay rejected request")
    return result["data"]


def razor_headers():
    credentials = f"{os.environ['RAZORPAY_KEY_ID']}:{os.environ['RAZORPAY_KEY_SECRET']}"
    return {"Authorization": "Basic " + base64.b64encode(credentials.encode()).decode("ascii")}


async def checkout(order):
    ref = order["reference"]
    label = term_label(order.get("access_term", "lifetime"))
    if order["provider"] == "Razorpay":
        result = await request("POST", RAZOR, headers=razor_headers(), json={
            "type": "upi_qr", "name": "Reaction Bot Pro", "usage": "single_use",
            "fixed_amount": True, "payment_amount": int(Decimal(order["amount"]) * 100),
            "description": f"Reaction Bot Pro Premium - {label}",
            "notes": {"reference": ref}, "close_by": int(time.time()) + TTL,
        })
        return result["id"], result["image_url"]
    if order["provider"] != "Binance Pay":
        raise ValueError("Unknown provider")
    result = await binance("/v3/order", {
        "env": {"terminalType": "WEB"}, "merchantTradeNo": ref,
        "orderAmount": float(order["amount"]), "currency": "USDT",
        "description": f"Reaction Bot Pro Premium - {label}",
        "orderExpireTime": int((time.time() + TTL) * 1000),
        "goodsDetails": [{"goodsType": "02", "goodsCategory": "Z000",
                          "referenceGoodsId": ref, "goodsName": f"Premium - {label}"}],
    })
    return result["prepayId"], result["checkoutUrl"]


async def verify_qr(order):
    url = f"{RAZOR}/{order['provider_id']}"
    paise = Decimal(str(order["amount"])) * 100
    qr = await request("GET", url, headers=razor_headers())
    if (order["currency"] != "INR" or qr["id"] != order["provider_id"]
            or qr["notes"]["reference"] != order["reference"] or qr["type"] != "upi_qr"
            or qr["usage"] != "single_use" or not qr["fixed_amount"] or qr["payment_amount"] != paise):
        raise ValueError("Razorpay QR mismatch")
    if qr["payments_count_received"] == 0 and qr["payments_amount_received"] == 0:
        reason = qr.get("close_reason") or qr.get("closed_reason")
        if qr["status"] == "closed" and reason in ("expired", "on_demand"):
            return "closed"
        return "pending"
    if qr["payments_count_received"] != 1 or qr["payments_amount_received"] != paise:
        raise ValueError("Unexpected QR payment total")
    # A closed QR alone can also mean expiry. Require an actual captured INR payment.
    payments = await request("GET", url + "/payments", headers=razor_headers())
    for payment in payments["items"]:
        if (payment["status"] == "captured" and payment["currency"] == "INR"
                and payment["amount"] == paise and payment["amount_refunded"] == 0
                and not payment.get("refund_status")):
            return "paid"
    return "pending"


async def verify(order):
    if order["provider"] == "Razorpay":
        return await verify_qr(order)
    if order["provider"] != "Binance Pay" or order["currency"] != "USDT":
        raise ValueError("Unexpected payment method")
    data = await binance("/v2/order/query", {"merchantTradeNo": order["reference"]})
    if (str(data["prepayId"]) != order["provider_id"] or data["merchantTradeNo"] != order["reference"]
            or data["currency"] != "USDT" or Decimal(str(data["orderAmount"])) != Decimal(str(order["amount"]))):
        raise ValueError("Binance order mismatch")
    if data["status"] == "PAID":
        return "paid"
    if data["status"] in ("CANCELED", "EXPIRED", "ERROR"):
        return "closed"
    return "pending"


async def paid_user_ids():
    """Bulk entitlement check for the admin inventory, including lifetime plans."""
    sb = await db.get_client()

    def query():
        fields = "user_id" if legacy_schema else "user_id,expires_at"
        return sb.table(TABLE).select(fields).eq("status", "paid").order("user_id")

    rows = await db._fetch_all(query)
    now = datetime.now(timezone.utc)
    return {int(row["user_id"]) for row in rows if not row.get("expires_at") or
            datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00")) > now}


async def current(uid):
    sb = await db.get_client()
    result = (await sb.table(TABLE).select("*").eq("user_id", uid)
              .in_("status", ["pending", "paid"]).limit(1).execute())
    order = result.data[0] if result.data else None
    if order and order["status"] == "paid" and order.get("expires_at"):
        now = datetime.now(timezone.utc)
        if datetime.fromisoformat(order["expires_at"].replace("Z", "+00:00")) <= now:
            # Release the one-open-order index for renewal, preserving the receipt.
            await (sb.table(TABLE).update({"status": "closed"}).eq("reference", order["reference"])
                   .eq("status", "paid").lte("expires_at", now.isoformat()).execute())
            return None
    return order


async def create(uid, bot_id, provider, amount, currency, term="lifetime"):
    order = dict(reference=secrets.token_hex(16), user_id=uid, bot_id=bot_id,
                 provider=provider, amount=amount, currency=currency, status="pending", access_term=parse_term(term))
    if legacy_schema:
        if term != "lifetime":
            raise ValueError("Timed access requires the Premium plan migration")
        del order["access_term"]
    pid, url = await checkout(order)
    if not pid or urlparse(url).scheme != "https" or not urlparse(url).hostname:
        raise ValueError("Invalid checkout response")
    order.update(provider_id=str(pid), url=url)
    # Publish only after insertion. The partial unique index blocks concurrent
    # checkouts for the same user across main bots and process restarts.
    sb = await db.get_client()
    await sb.table(TABLE).insert(order).execute()
    return order


async def settle(order):
    """Only the process that changes a pending row should send a receipt."""
    status = await verify(order)
    if status == "pending":
        return status
    sb = await db.get_client()
    update = {"status": status}
    if status == "paid" and not legacy_schema:
        start = datetime.now(timezone.utc)
        end = expiry(start, order.get("access_term", "lifetime"))
        update.update(paid_at=start.isoformat(), expires_at=end.isoformat() if end else None)
    changed = (await sb.table(TABLE).update(update)
               .eq("reference", order["reference"]).eq("status", "pending").execute()).data
    if not changed:
        return "unchanged"
    order.update(update)
    return status


async def pending_orders(bot_ids):
    sb = await db.get_client()
    return await db._fetch_all(lambda: sb.table(TABLE).select("*").eq("status", "pending")
                               .in_("bot_id", bot_ids).order("reference"))
