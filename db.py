"""
Supabase (hosted Postgres) storage layer for worker bots, force-join
channels, global settings, and main-bot users.

Isse pehle ye project SQLite (aiosqlite) use karta tha — ab poora storage
layer Supabase par shift ho gaya hai, taaki data cloud me safe rahe, kabhi
bhi kahin se access ho sake, aur multiple servers/restarts ke beech bhi
persist rahe.

Tables Supabase project me pehle se ban jaani chahiye — `supabase_schema.sql`
file ko apne Supabase project ke SQL Editor me run kar dein (ek hi baar).

Har function ka naam aur behaviour purane SQLite version jaisa hi rakha gaya
hai, isliye baaki poora bot (main.py / worker_manager.py) bina kisi change
ke isi naye storage layer ke saath kaam karta hai.
"""

from datetime import datetime, timezone
import logging

from supabase import acreate_client, AsyncClient

from config import (
    SUPABASE_URL,
    SUPABASE_KEY,
    DEFAULT_REACTIONS,
    DEFAULT_WELCOME_MESSAGE,
    REFERRAL_REWARD_INR,
    MIN_WITHDRAW_INR,
)

logger = logging.getLogger("db")

_client: AsyncClient | None = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# Supabase/PostgREST ek request me by-default sirf 1000 rows deta hai.
# Isliye jahan "sab rows" chahiye (sab worker bots, sab users) wahan pages
# me padhte hain — warna 1000 ke baad ke bots resume nahi hote aur
# broadcast sirf pehle 1000 users tak pahunchta.
_PAGE_SIZE = 1000


async def _fetch_all(build_query) -> list:
    rows: list = []
    start = 0
    while True:
        res = await build_query().range(start, start + _PAGE_SIZE - 1).execute()
        batch = res.data or []
        rows.extend(batch)
        if len(batch) < _PAGE_SIZE:
            break
        start += _PAGE_SIZE
    return rows


async def get_client() -> AsyncClient:
    """Lazily create (once) and reuse a single async Supabase client."""
    global _client
    if _client is None:
        if not SUPABASE_URL or "PASTE_YOUR" in SUPABASE_URL:
            raise RuntimeError(
                "SUPABASE_URL set nahi hai. config.py me (ya env var se) apna "
                "Supabase project URL daalein."
            )
        if not SUPABASE_KEY or "PASTE_YOUR" in SUPABASE_KEY:
            raise RuntimeError(
                "SUPABASE_KEY set nahi hai. config.py me (ya env var se) apni "
                "Supabase service_role key daalein."
            )
        _client = await acreate_client(SUPABASE_URL, SUPABASE_KEY)
    return _client


async def reset_client():
    """Stale / toote hue connection (host sleep, Supabase restart, network blip)
    ke baad naya Supabase client banane ke liye — purana drop kar dete hain,
    agli get_client() call naya connection pool bana deti hai."""
    global _client
    _client = None


async def init_db():
    """Sirf connection verify karta hai — tables supabase_schema.sql se banti hain."""
    await get_client()


# ---------- Worker bots ----------

async def add_bot(token: str, owner_id: int, bot_username: str):
    sb = await get_client()
    await sb.table("worker_bots").upsert(
        {
            "token": token,
            "owner_id": owner_id,
            "bot_username": bot_username,
            "reactions": ",".join(DEFAULT_REACTIONS),
            "welcome_message": DEFAULT_WELCOME_MESSAGE,
            "is_active": True,
        },
        on_conflict="token",
    ).execute()


async def remove_bot(token: str, owner_id: int) -> bool:
    sb = await get_client()
    res = (
        await sb.table("worker_bots")
        .delete()
        .eq("token", token)
        .eq("owner_id", owner_id)
        .execute()
    )
    await sb.table("force_join_channels").delete().eq("token", token).execute()
    return bool(res.data)


async def get_bot(token: str):
    sb = await get_client()
    res = await sb.table("worker_bots").select("*").eq("token", token).maybe_single().execute()
    return res.data if res else None


async def get_bots_by_owner(owner_id: int):
    sb = await get_client()
    res = await sb.table("worker_bots").select("*").eq("owner_id", owner_id).execute()
    return res.data or []


async def get_all_active_bots():
    sb = await get_client()
    return await _fetch_all(
        lambda: sb.table("worker_bots").select("*").eq("is_active", True).order("token")
    )


async def set_reactions(token: str, owner_id: int, reactions: list) -> bool:
    sb = await get_client()
    res = (
        await sb.table("worker_bots")
        .update({"reactions": ",".join(reactions)})
        .eq("token", token)
        .eq("owner_id", owner_id)
        .execute()
    )
    return bool(res.data)


async def set_welcome_message(token: str, owner_id: int, text: str) -> bool:
    sb = await get_client()
    res = (
        await sb.table("worker_bots")
        .update({"welcome_message": text})
        .eq("token", token)
        .eq("owner_id", owner_id)
        .execute()
    )
    return bool(res.data)


# ---------- Force join channels ----------

async def add_force_join_channel(token: str, channel: str):
    sb = await get_client()
    await sb.table("force_join_channels").upsert(
        {"token": token, "channel": channel},
        on_conflict="token,channel",
    ).execute()


async def remove_force_join_channel(token: str, channel: str):
    sb = await get_client()
    await sb.table("force_join_channels").delete().eq("token", token).eq(
        "channel", channel
    ).execute()


async def list_force_join_channels(token: str) -> list[str]:
    sb = await get_client()
    try:
        res = await sb.table("force_join_channels").select("channel").eq("token", token).execute()
    except Exception as e:
        logger.warning(f"force_join_channels read fail hui: {e}")
        return []
    return [r["channel"] for r in (res.data or [])]


# ---------- Global settings (key-value) ----------

async def get_setting(key: str, default: str = None) -> str:
    sb = await get_client()
    res = await sb.table("settings").select("value").eq("key", key).maybe_single().execute()
    if res and res.data:
        return res.data["value"]
    return default


async def set_setting(key: str, value: str):
    sb = await get_client()
    await sb.table("settings").upsert(
        {"key": key, "value": value}, on_conflict="key"
    ).execute()


# ---------- Users (main-bot users, used for broadcast + ban) ----------

async def add_user(
    user_id: int, username: str = None, first_name: str = None, referred_by: int | None = None
) -> bool:
    """User save/update karta hai. Naya user hone par True, pehle se maujood
    user hone par False return karta hai (isse admin ko "New user joined"
    notification bhejne me use hota hai)."""
    sb = await get_client()
    now_iso = _now_iso()
    existing = (
        await sb.table("users").select("user_id").eq("user_id", user_id).maybe_single().execute()
    )
    if existing and existing.data:
        await sb.table("users").update(
            {"username": username, "first_name": first_name, "last_seen": now_iso}
        ).eq("user_id", user_id).execute()
        return False
    row = {
        "user_id": user_id,
        "username": username,
        "first_name": first_name,
        "joined_at": now_iso,
        "last_seen": now_iso,
        "is_banned": False,
    }
    if referred_by:
        row["referred_by"] = referred_by  # sirf BRAND-NEW user par set hota hai
    await sb.table("users").insert(row).execute()
    return True


async def is_banned(user_id: int) -> bool:
    sb = await get_client()
    res = await sb.table("users").select("is_banned").eq("user_id", user_id).maybe_single().execute()
    if res and res.data:
        return bool(res.data.get("is_banned"))
    return False


async def set_ban(user_id: int, banned: bool) -> bool:
    sb = await get_client()
    res = (
        await sb.table("users")
        .update({"is_banned": banned})
        .eq("user_id", user_id)
        .execute()
    )
    return bool(res.data)


async def get_all_user_ids(exclude_banned: bool = True) -> list[int]:
    sb = await get_client()

    def build():
        q = sb.table("users").select("user_id")
        if exclude_banned:
            q = q.eq("is_banned", False)
        return q.order("user_id")

    rows = await _fetch_all(build)
    return [r["user_id"] for r in rows]


async def get_all_users() -> list:
    sb = await get_client()
    return await _fetch_all(
        lambda: sb.table("users").select("*").order("joined_at", desc=True).order("user_id")
    )


async def count_users() -> int:
    sb = await get_client()
    res = await sb.table("users").select("user_id", count="exact").execute()
    return res.count or 0


async def count_banned_users() -> int:
    sb = await get_client()
    res = (
        await sb.table("users").select("user_id", count="exact").eq("is_banned", True).execute()
    )
    return res.count or 0


async def count_bots() -> int:
    sb = await get_client()
    res = await sb.table("worker_bots").select("token", count="exact").execute()
    return res.count or 0


async def count_active_bots() -> int:
    sb = await get_client()
    res = (
        await sb.table("worker_bots")
        .select("token", count="exact")
        .eq("is_active", True)
        .execute()
    )
    return res.count or 0


async def get_all_bots():
    sb = await get_client()
    return await _fetch_all(lambda: sb.table("worker_bots").select("*").order("token"))


async def get_user(user_id: int):
    sb = await get_client()
    res = await sb.table("users").select("*").eq("user_id", user_id).maybe_single().execute()
    return res.data if res else None


async def get_banned_users(limit: int = 50, offset: int = 0) -> list:
    sb = await get_client()
    res = (
        await sb.table("users")
        .select("*")
        .eq("is_banned", True)
        .order("last_seen", desc=True)
        .range(offset, offset + limit - 1)
        .execute()
    )
    return res.data or []


# ---------- Scheduled broadcasts ----------

async def add_scheduled_broadcast(
    content_chat_id: int,
    content_message_id: int,
    scheduled_at_iso: str,
    created_by: int,
    buttons_json: str | None = None,
) -> int:
    """buttons_json: broadcast ke saath jaane wale coloured inline buttons
    (JSON string). Iske liye scheduled_broadcasts table me `buttons` column
    chahiye (supabase_schema.sql me alter table line dekhein)."""
    sb = await get_client()
    row = {
        "content_chat_id": content_chat_id,
        "content_message_id": content_message_id,
        "scheduled_at": scheduled_at_iso,
        "created_by": created_by,
        "status": "pending",
    }
    if buttons_json:
        row["buttons"] = buttons_json
    res = await sb.table("scheduled_broadcasts").insert(row).execute()
    return res.data[0]["id"] if res.data else None


async def get_due_scheduled_broadcasts() -> list:
    """Un pending broadcasts ko laata hai jinka scheduled time aa chuka hai."""
    sb = await get_client()
    now_iso = _now_iso()
    res = (
        await sb.table("scheduled_broadcasts")
        .select("*")
        .eq("status", "pending")
        .lte("scheduled_at", now_iso)
        .execute()
    )
    return res.data or []


async def get_pending_scheduled_broadcasts() -> list:
    sb = await get_client()
    res = (
        await sb.table("scheduled_broadcasts")
        .select("*")
        .eq("status", "pending")
        .order("scheduled_at")
        .execute()
    )
    return res.data or []


async def get_scheduled_broadcast(broadcast_id: int):
    sb = await get_client()
    res = (
        await sb.table("scheduled_broadcasts")
        .select("*")
        .eq("id", broadcast_id)
        .maybe_single()
        .execute()
    )
    return res.data if res else None


async def cancel_scheduled_broadcast(broadcast_id: int) -> bool:
    sb = await get_client()
    res = (
        await sb.table("scheduled_broadcasts")
        .update({"status": "cancelled"})
        .eq("id", broadcast_id)
        .eq("status", "pending")
        .execute()
    )
    return bool(res.data)


async def mark_broadcast_sent(broadcast_id: int, sent_count: int, failed_count: int, status: str = "sent"):
    sb = await get_client()
    await sb.table("scheduled_broadcasts").update(
        {
            "status": status,
            "sent_at": _now_iso(),
            "sent_count": sent_count,
            "failed_count": failed_count,
        }
    ).eq("id", broadcast_id).execute()


# ---------- Main bot force-join channels ----------

async def add_main_force_join_channel(channel: str):
    sb = await get_client()
    await sb.table("main_force_join_channels").upsert(
        {"channel": channel}, on_conflict="channel"
    ).execute()


async def remove_main_force_join_channel(channel: str):
    sb = await get_client()
    await sb.table("main_force_join_channels").delete().eq("channel", channel).execute()


async def list_main_force_join_channels() -> list[str]:
    sb = await get_client()
    try:
        res = await sb.table("main_force_join_channels").select("channel").execute()
    except Exception as e:
        logger.warning(
            f"main_force_join_channels table read fail hui (shayad table exist nahi karti — "
            f"naya supabase_schema.sql SQL Editor me run karein): {e}"
        )
        return []
    return [r["channel"] for r in (res.data or [])]


# ---------- Refer & Earn ----------
#
# Wallet users table me hai (ref_balance / ref_total_earned / ref_count).
# Reward credit aur withdrawal Postgres functions (supabase_schema.sql) se hote
# hain taaki double-credit ya overdraft kabhi na ho (atomic).

def _num(x) -> float:
    try:
        return round(float(x or 0), 2)
    except (TypeError, ValueError):
        return 0.0


async def get_ref_enabled() -> bool:
    return (await get_setting("ref_enabled", "1")) != "0"


async def set_ref_enabled(enabled: bool):
    await set_setting("ref_enabled", "1" if enabled else "0")


async def get_ref_reward() -> float:
    raw = await get_setting("ref_reward", None)
    return _num(raw) if raw not in (None, "") else float(REFERRAL_REWARD_INR)


async def set_ref_reward(amount: float):
    await set_setting("ref_reward", str(round(float(amount), 2)))


async def get_min_withdraw() -> float:
    raw = await get_setting("ref_min_withdraw", None)
    return _num(raw) if raw not in (None, "") else float(MIN_WITHDRAW_INR)


async def set_min_withdraw(amount: float):
    await set_setting("ref_min_withdraw", str(round(float(amount), 2)))


async def get_ref_stats(user_id: int) -> dict:
    """Ek user ka referral summary: balance, total earned, qualified refs,
    aur kitne log uske link se aaye (qualified + pending)."""
    sb = await get_client()
    u = await get_user(user_id) or {}
    res = await sb.table("users").select("user_id", count="exact").eq("referred_by", user_id).execute()
    return {
        "balance": _num(u.get("ref_balance")),
        "earned": _num(u.get("ref_total_earned")),
        "qualified": int(u.get("ref_count") or 0),
        "invited": res.count or 0,
    }


async def credit_referral(referrer_id: int, referred_id: int, amount: float) -> bool:
    """Reward ek referred user ke liye SIRF ek baar milta hai (DB unique
    constraint). True = ab credit hua, False = pehle hi ho chuka tha."""
    sb = await get_client()
    res = await sb.rpc(
        "credit_referral",
        {"p_referrer": referrer_id, "p_referred": referred_id, "p_amount": amount},
    ).execute()
    return bool(res.data)


async def request_withdrawal(user_id: int, amount: float, upi_id: str):
    """Balance se amount kaat kar withdrawal request banata hai. Request id
    return karta hai, ya None agar balance kam hai."""
    sb = await get_client()
    res = await sb.rpc(
        "request_withdrawal",
        {"p_user": user_id, "p_amount": amount, "p_upi": upi_id},
    ).execute()
    return res.data if res.data else None


async def resolve_withdrawal(withdrawal_id: int, status: str) -> bool:
    """status: 'paid' ya 'rejected' (rejected par amount wapas wallet me)."""
    sb = await get_client()
    res = await sb.rpc(
        "resolve_withdrawal", {"p_id": withdrawal_id, "p_status": status}
    ).execute()
    return bool(res.data)


async def get_withdrawal(withdrawal_id: int):
    sb = await get_client()
    res = await sb.table("withdrawals").select("*").eq("id", withdrawal_id).maybe_single().execute()
    return res.data if res else None


async def get_user_withdrawals(user_id: int, limit: int = 10) -> list:
    sb = await get_client()
    res = (
        await sb.table("withdrawals")
        .select("*")
        .eq("user_id", user_id)
        .order("id", desc=True)
        .limit(limit)
        .execute()
    )
    return res.data or []


async def get_pending_withdrawals(limit: int = 20) -> list:
    sb = await get_client()
    res = (
        await sb.table("withdrawals")
        .select("*")
        .eq("status", "pending")
        .order("id")
        .limit(limit)
        .execute()
    )
    return res.data or []


async def count_pending_withdrawals() -> int:
    sb = await get_client()
    res = await sb.table("withdrawals").select("id", count="exact").eq("status", "pending").execute()
    return res.count or 0


# ---------- Per-channel / per-group reaction settings ----------

async def register_worker_chat(token: str, chat_id: int, title: str, chat_type: str):
    sb = await get_client()
    await sb.table("worker_chat_settings").upsert(
        {"token": token, "chat_id": chat_id, "chat_title": title or str(chat_id),
         "chat_type": chat_type, "updated_at": _now_iso()},
        on_conflict="token,chat_id",
    ).execute()


async def list_worker_chats(token: str) -> list[dict]:
    sb = await get_client()
    res = await sb.table("worker_chat_settings").select("*").eq("token", token).order("updated_at", desc=True).execute()
    return res.data or []


async def get_worker_chat_settings(token: str, chat_id: int) -> dict:
    sb = await get_client()
    res = await sb.table("worker_chat_settings").select("*").eq("token", token).eq("chat_id", chat_id).maybe_single().execute()
    return res.data or {"enabled": True, "smart_mode": False, "reactions": None}


async def update_worker_chat_settings(token: str, chat_id: int, **fields):
    allowed = {"enabled", "smart_mode", "reactions"}
    payload = {k: v for k, v in fields.items() if k in allowed}
    if not payload:
        return False
    payload["updated_at"] = _now_iso()
    sb = await get_client()
    res = await sb.table("worker_chat_settings").update(payload).eq("token", token).eq("chat_id", chat_id).execute()
    return bool(res.data)

# ---------- Reaction analytics and worker health ----------

async def record_worker_event(token: str, chat_id: int, success: bool, error: str = None):
    """Atomically record a reaction attempt and refresh worker health metadata."""
    sb = await get_client()
    await sb.rpc("record_worker_reaction_event", {
        "p_token": token, "p_chat_id": int(chat_id),
        "p_success": bool(success), "p_error": (str(error)[:500] if error else None),
    }).execute()


async def get_worker_analytics(token: str = None, days: int = 7) -> dict:
    from datetime import timedelta
    sb = await get_client()
    since = (datetime.now(timezone.utc) - timedelta(days=max(1, min(int(days), 90)))).date().isoformat()
    q = sb.table("worker_reaction_daily").select("*").gte("day", since)
    if token:
        q = q.eq("token", token)
    res = await q.execute()
    rows = res.data or []
    return {
        "success": sum(int(r.get("success_count") or 0) for r in rows),
        "failed": sum(int(r.get("failed_count") or 0) for r in rows),
        "chats": len({(r.get("token"), r.get("chat_id")) for r in rows}),
        "rows": rows,
    }


async def get_worker_health(token: str = None) -> list[dict]:
    sb = await get_client()
    q = sb.table("worker_health").select("*").order("updated_at", desc=True).limit(100)
    if token:
        q = q.eq("token", token)
    res = await q.execute()
    return res.data or []
